// sha256d_scan_lanes: N independent nonce lanes, one SHA-256 round per clock,
// all lanes in lockstep so a single rotating K bank and one shared round
// counter serve them all.
//
// Why: the old sha256_compress unrolled U rounds *in series inside one clock*
// and ran at ~14 MHz because that 8-round chain was the critical path.
// Throughput was U*f(U)/128, flat in U.  Here each lane does one round per
// clock, so the critical path is a single round and throughput is
// LANES*f/128 - straight-line in the number of lanes.
//
// The message schedule is computed one round ahead (w_next -> w_reg) so its
// adders are not in the round's critical path.
//
// Interface is identical to the old sha256d_scan except for the parameter.
`include "k_rom.vh"
`default_nettype none

// ---------------------------------------------------------------- one lane
module sha256_lane (
    input  wire         clk,
    input  wire         rst,
    input  wire         load,        // latch state_i/block_i
    input  wire         step,        // advance one round
    input  wire [255:0] state_i,
    input  wire [511:0] block_i,     // W0 in the top word
    input  wire [31:0]  k,
    output wire [255:0] state_o      // final add (valid after round 63)
);
    function [31:0] rotr(input [31:0] x, input [4:0] n);
        rotr = (x >> n) | (x << (32 - n));
    endfunction
    function [31:0] sig0(input [31:0] x);
        sig0 = rotr(x, 6'd7) ^ rotr(x, 6'd18) ^ (x >> 3);
    endfunction
    function [31:0] sig1(input [31:0] x);
        sig1 = rotr(x, 6'd17) ^ rotr(x, 6'd19) ^ (x >> 10);
    endfunction

    reg [31:0] a, b, c, d, e, f, g, h;
    reg [31:0] s0, s1, s2, s3, s4, s5, s6, s7;   // state at the start

    // One 16-word sliding window holds the schedule word for this round at
    // win[0] and the next fifteen at win[1..15]; after the 16th round it is
    // fed entirely by the schedule.  No separate block-word queue and no
    // round-index mux: one register file per lane.
    reg [31:0] win [0:15];

    wire [31:0] w_cur = win[0];
    // W[r+16] = s1(W[r+14]) + W[r+9] + s0(W[r+1]) + W[r]
    wire [31:0] sched = sig1(win[14]) + win[9] + sig0(win[1]) + win[0];

    wire [31:0] na, ne;
    sha256_round rnd (.a(a), .b(b), .c(c), .d(d), .e(e), .f(f), .g(g), .h(h),
                      .k(k), .w(w_cur), .a_o(na), .e_o(ne));

    integer j;
    always @(posedge clk) begin
        if (rst) begin
            a <= 32'h6A09E667; b <= 32'hBB67AE85; c <= 32'h3C6EF372; d <= 32'hA54FF53A;
            e <= 32'h510E527F; f <= 32'h9B05688C; g <= 32'h1F83D9AB; h <= 32'h5BE0CD19;
        end else if (load) begin
            {a, b, c, d, e, f, g, h} <= state_i;
            {s0, s1, s2, s3, s4, s5, s6, s7} <= state_i;
            for (j = 0; j < 16; j = j + 1)
                win[j] <= block_i[511 - 32*j -: 32];       // win[0]=W0 .. win[15]=W15
        end else if (step) begin
            a <= na; b <= a; c <= b; d <= c;
            e <= ne; f <= e; g <= f; h <= g;
            for (j = 0; j < 15; j = j + 1)
                win[j] <= win[j + 1];
            win[15] <= sched;
        end
    end

    assign state_o = {a + s0, b + s1, c + s2, d + s3,
                      e + s4, f + s5, g + s6, h + s7};
endmodule

// ----------------------------------------------------------------- scanner
module sha256d_scan_lanes #(
    parameter LANES = 8
) (
    input  wire         clk,
    input  wire         rst,
    input  wire         job_start,
    input  wire [255:0] job_mid,
    input  wire [95:0]  job_tail,
    input  wire [31:0]  job_nonce0,
    input  wire [255:0] job_tgt,
    output wire         busy,
    output reg          hit,
    output reg  [31:0]  hit_nonce,
    output reg  [255:0] hit_digest,
    output reg  [31:0]  scanned
);
    localparam S_IDLE = 2'd0, S_INNER = 2'd1, S_OUTER = 2'd2;

    function [31:0] nswap32(input [31:0] x);      // value -> header byte order
        nswap32 = {x[7:0], x[15:8], x[23:16], x[31:24]};
    endfunction

    localparam [2047:0] K_ROM = `K_ROM_VALUE;
    wire [255:0] iv = {32'h6A09E667, 32'hBB67AE85, 32'h3C6EF372, 32'hA54FF53A,
                       32'h510E527F, 32'h9B05688C, 32'h1F83D9AB, 32'h5BE0CD19};

    reg [1:0]   phase;
    reg [6:0]   rcount;                 // 0..64; 64 = pass finished
    reg         load_lane;              // one-cycle load strobe into the lanes
    reg [255:0] mid_r, tgt_r;
    reg [95:0]  tail_r;

    reg [31:0]  nonces   [0:LANES-1];
    wire [255:0] lane_st [0:LANES-1];

    reg  [31:0] k_reg;                  // K for the round being executed
    // K for the next round, fetched from the constant table one cycle early so
    // the mux is registered and off the round's critical path.  This replaces
    // a 64x32 shift-register bank (2048 FFs and long-range shift wires).
    wire [31:0] k_next = K_ROM[2047 - 32*((rcount == 7'd63) ? 7'd63 : (rcount + 7'd1)) -: 32];

    // one round per clock while a pass is running; combinational so the round
    // index and the strobe agree (a registered strobe ran every round one
    // cycle late, with the wrong round number)
    wire step = (phase != S_IDLE) && !load_lane && (rcount < 7'd64);

    // lane load data is combinational from the phase: no per-lane copies of
    // the midstate and the 512-bit block (that was 768 FFs per lane)
    genvar i;
    generate
        for (i = 0; i < LANES; i = i + 1) begin : g_lane
            wire [511:0] blk_inner = {tail_r, nswap32(nonces[i]),
                                      32'h8000_0000, 320'd0, 32'h0000_0280};
            wire [511:0] blk_outer = {lane_st[i], 32'h8000_0000,
                                      32'd0, 32'd0, 32'd0, 32'd0, 32'd0, 32'd0,
                                      32'h0000_0100};
            sha256_lane lane (
                .clk(clk), .rst(rst), .load(load_lane), .step(step),
                .state_i((phase == S_OUTER) ? iv : mid_r),
                .block_i((phase == S_OUTER) ? blk_outer : blk_inner),
                .k(k_reg), .state_o(lane_st[i])
            );
        end
    endgenerate

    // byte-reversed digest = hash number, one per lane
    wire [255:0] hn [0:LANES-1];
    genvar gi;
    generate
        for (gi = 0; gi < LANES; gi = gi + 1) begin : g_rev
            for (genvar b = 0; b < 32; b = b + 1) begin : g_byte
                assign hn[gi][8*b +: 8] = lane_st[gi][8*(31 - b) +: 8];
            end
        end
    endgenerate

    assign busy = (phase != S_IDLE);

    integer j;
    reg         any_hit;
    reg [31:0]  win_nonce;
    reg [31:0]  win_idx;
    reg [255:0] win_digest;

    always @(posedge clk) begin
        load_lane <= 1'b0;
        if (rst) begin
            phase   <= S_IDLE;
            hit     <= 1'b0;
            scanned <= 32'd0;
            rcount  <= 7'd0;
        end else begin
            case (phase)
            S_IDLE: if (job_start) begin
                mid_r  <= job_mid;
                tail_r <= job_tail;
                tgt_r  <= job_tgt;
                for (j = 0; j < LANES; j = j + 1)
                    nonces[j] <= job_nonce0 + j;
                hit       <= 1'b0;
                scanned   <= 32'd0;
                rcount    <= 7'd0;
                k_reg     <= K_ROM[2047 -: 32];
                load_lane <= 1'b1;
                phase     <= S_INNER;
            end

            S_INNER: if (!load_lane) begin
                if (rcount < 7'd64) begin
                    k_reg  <= k_next;
                    rcount <= rcount + 7'd1;
                end else begin
                    // inner digest is ready: the phase mux feeds the outer pass
                    k_reg <= K_ROM[2047 -: 32];
                    rcount    <= 7'd0;
                    load_lane <= 1'b1;
                    phase     <= S_OUTER;
                end
            end

            S_OUTER: if (!load_lane) begin
                if (rcount < 7'd64) begin
                    k_reg  <= k_next;
                    rcount <= rcount + 7'd1;
                end else begin
                    // compare every lane; the lowest index wins
                    any_hit    = 1'b0;
                    win_nonce  = 32'd0;
                    win_idx    = 32'd0;
                    win_digest = 256'd0;
                    for (j = 0; j < LANES; j = j + 1) begin
                        if (!any_hit && hn[j] <= tgt_r) begin
                            any_hit    = 1'b1;
                            win_nonce  = nonces[j];
                            win_idx    = j;
                            win_digest = lane_st[j];
                        end
                    end
                    if (any_hit) begin
                        scanned   <= scanned + win_idx + 1;
                        hit       <= 1'b1;
                        hit_nonce <= win_nonce;
                        hit_digest<= win_digest;
                        phase     <= S_IDLE;
                    end else begin
                        scanned <= scanned + LANES;
                        for (j = 0; j < LANES; j = j + 1)
                            nonces[j] <= nonces[j] + LANES;
                        k_reg <= K_ROM[2047 -: 32];
                        rcount    <= 7'd0;
                        load_lane <= 1'b1;
                        phase     <= S_INNER;
                    end
                end
            end
            endcase
        end
    end
endmodule
`default_nettype wire
