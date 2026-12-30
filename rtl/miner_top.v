// miner_top: UART protocol (docs/protocol.md) + sha256d_scan + LEDs + XADC.
//
// Clocking: MMCM from the 100 MHz board clock.  CLKOUT0 = 800/62.5 = 12.8 MHz
// core domain (the P&R'd core closes ~15-17 MHz, see PLAN risks); UART_DIV=111
// makes the UART exactly 115200 from that clock, so baud and core always move
// together.  CLKOUT1 = 50 MHz feeds the XADC's DCLKIN (HAS_XADC=1 only).
//
// SIMULATION builds use mmcm_stub (pass-through) and a tied-off temp; the tb
// speaks the protocol on uart_rxd/uart_txd at UART_DIV.
//
// Byte stores (pvec/tvec) are packed vectors, not memory arrays: iverilog
// mis-evaluates continuous part-select assigns whose RHS reads a memory
// element from a generate (see commit history), and variable-based part
// selects on a reg vector are unambiguous everywhere.
`default_nettype none
module miner_top #(
    parameter integer LANES    = 8,            // parallel nonce lanes
    parameter integer CLKOUT0_DIV = 64,        // 800 MHz VCO / this = core clock
    parameter integer UART_DIV = 109,          // 12.5 MHz / 115200 = 108.5 -> 109 (-0.45 %)
    parameter integer STAT_CYC = 12_500_000,   // 1 s at 12.5 MHz
    parameter         HAS_XADC = 0
) (
    input  wire       clk100,
    input  wire       uart_rxd,
    output wire       uart_txd,
    output wire [3:0] led
);
    localparam [7:0] OP_JOB = 8'h01, OP_HALT = 8'h03, OP_STATREQ = 8'h04;
    localparam [7:0] OP_ACK = 8'h83, OP_HIT = 8'h81, OP_STAT = 8'h82;

    // ------------------------------------------------------------ clock/reset
    wire clk_core;
`ifdef SIMULATION
    mmcm_stub #(.DIV(1)) mmcm (.clk_i(clk100), .clk_o(clk_core));
`else
    wire clkfb, mmcm0, mmcm1;
    MMCME2_BASE #(
        .BANDWIDTH("OPTIMIZED"),
        .CLKFBOUT_MULT_F(8.0),       // VCO 800 MHz
        .CLKIN1_PERIOD(10.0),
        .CLKOUT0_DIVIDE_F(CLKOUT0_DIV), // core clock = 800 MHz / CLKOUT0_DIV
        .CLKOUT1_DIVIDE(16),         // 50 MHz XADC
        .CLKOUT2_DIVIDE(1), .CLKOUT3_DIVIDE(1), .CLKOUT4_DIVIDE(1),
        .CLKOUT5_DIVIDE(1), .CLKOUT6_DIVIDE(1),
        .CLKOUT0_DUTY_CYCLE(50.0), .CLKOUT1_DUTY_CYCLE(50.0),
        .CLKOUT2_DUTY_CYCLE(50.0), .CLKOUT3_DUTY_CYCLE(50.0),
        .CLKOUT4_DUTY_CYCLE(50.0), .CLKOUT5_DUTY_CYCLE(50.0),
        .CLKOUT6_DUTY_CYCLE(50.0)
    ) mmcm (
        .CLKIN1(clk100), .PWRDWN(1'b0), .RST(1'b0),
        .CLKOUT0(mmcm0), .CLKOUT0B(), .CLKOUT1(mmcm1), .CLKOUT1B(),
        .CLKOUT2(), .CLKOUT2B(), .CLKOUT3(), .CLKOUT3B(), .CLKOUT4(),
        .CLKOUT5(), .CLKOUT6(),
        .CLKFBOUT(clkfb), .CLKFBIN(clkfb), .LOCKED()
    );
    BUFG bufg_core (.I(mmcm0), .O(clk_core));
    wire clk50 = mmcm1;              // used only inside the HAS_XADC generate
`endif

    // saturating warm-up: ~5 ms of reset, then release
    reg [23:0] warm = 0;
    reg        rst = 1;
    always @(posedge clk_core) begin
        if (!warm[23]) warm <= warm + 1'b1;
        rst <= ~(|warm[23:16]);
    end

    // ---------------------------------------------------------------- RX line
    wire [7:0] byte_rx;
    wire       byte_stb;
    uart_rx #(.DIV(UART_DIV)) urx (
        .clk(clk_core), .rst(rst), .rxd(uart_rxd),
        .byte_o(byte_rx), .stb(byte_stb)
    );

    // ------------------------------------------------------------- RX frames
    // pvec holds the last JOB payload as 80 wire-order bytes: byte n (A5 and
    // opcode excluded) at pvec[8*(79-n) +: 8], so byte 0 ends up most
    // significant and the BE/LE views below are plain slices.
    reg [8*80-1:0] pvec = 0;
    reg [7:0] op_q, sum_q;
    reg [6:0] need;                    // payload bytes still expected
    reg [1:0] fstate = 0;              // 0 sync, 1 op, 2 payload/cks
    reg [23:0] gap = 0;                // inter-byte watchdog
    localparam [23:0] GAP_MAX = 24'd3 * 24'd10 * UART_DIV + 24'd1;
    reg job_evt = 0, halt_evt = 0, statreq_evt = 0;

    always @(posedge clk_core) begin
        job_evt <= 0; halt_evt <= 0; statreq_evt <= 0;
        if (rst)
            fstate <= 2'd0;
        else begin
            if (byte_stb) begin
                gap <= 0;
                case (fstate)
                    2'd0: if (byte_rx == 8'hA5) fstate <= 2'd1;
                    2'd1: begin                    // opcode
                        sum_q <= byte_rx;
                        op_q  <= byte_rx;
                        if (byte_rx == OP_JOB) begin
                            need <= 7'd80; fstate <= 2'd2;
                        end else if (byte_rx == OP_HALT || byte_rx == OP_STATREQ) begin
                            need <= 7'd0;  fstate <= 2'd2;
                        end else
                            fstate <= 2'd0;        // unknown or device-side echo
                    end
                    2'd2: begin                    // payload, then checksum
                        sum_q <= sum_q + byte_rx;
                        if (need != 0) begin
                            pvec[8*(need - 7'd1) +: 8] <= byte_rx;  // wire order
                            need <= need - 1'b1;
                        end else begin             // this byte is the checksum
                            fstate <= 2'd0;
                            if ((sum_q + byte_rx) == 8'h00)
                                case (op_q)
                                    OP_JOB:     job_evt <= 1;
                                    OP_HALT:    halt_evt <= 1;
                                    OP_STATREQ: statreq_evt <= 1;
                                    default: ;
                                endcase
                        end
                    end
                endcase
            end else if (gap >= GAP_MAX)
                fstate <= 2'd0;                    // byte gap -> resync
            else
                gap <= gap + 1'b1;
        end
    end

    // payload views: mid[32] tail[12] nonce0[4 LE] tgt[32].  Byte n lives at
    // pvec[8*(79-n) +: 8], so bytes a..b span pvec[8*(79-a)+7 : 8*(79-b)].
    wire [255:0] rx_mid  = pvec[8*80-1 : 8*48];    // bytes 0..31, byte 0 MSB
    wire [95:0]  rx_tail = pvec[8*48-1 : 8*36];    // bytes 32..43
    // bytes 44..47 on the wire are LE: byte 47 is the value's MSB
    wire [31:0]  rx_n0   = {pvec[8*32 +: 8], pvec[8*33 +: 8],
                            pvec[8*34 +: 8], pvec[8*35 +: 8]};
    wire [255:0] rx_tgt  = pvec[8*32-1 : 0];       // bytes 48..79

    // --------------------------------------------------------- job sequencer
    // a JOB while scanning preempts via a 1-cycle scan reset, then starts.
    reg [1:0] jst = 0;                 // 0 idle, 1 scan-rst, 2 pulse start
    reg       scan_rst, job_start;
    reg       hit_latched = 0;
    reg [31:0] ack_n0 = 0;             // nonce0 snapshot (pvec may be re-JOBed)
    reg [31:0] hit_scanned_l = 0;      // scanned at the hit, not at frame build
    always @(posedge clk_core) begin
        // job_evt also resets the scan.  A JOB while busy must preempt: the
        // scan only latches job_start in S_IDLE, so without this the new job
        // is ACKed and silently dropped while the old one keeps running.
        // scan_rst is registered (high at T+1) and job_start at T+2/3, so the
        // start pulse always lands after the reset has cleared.
        scan_rst  <= rst | halt_evt | job_evt;
        job_start <= 1'b0;
        if (rst) begin
            jst         <= 2'd0;
            hit_latched <= 1'b0;
        end else case (jst)
            2'd0: if (job_evt) begin
                      ack_n0      <= rx_n0;
                      jst         <= scan_busy ? 2'd1 : 2'd2;
                  end
            2'd1: jst <= 2'd2;
            // clear the latch on the start pulse, not on job_evt: scan_hit is
            // still high for one cycle after the job (it only clears on
            // scan_rst), and clearing the latch early re-triggers
            // scan_hit_evt -> a duplicate HIT frame with the old nonce.
            2'd2: begin jst <= 2'd0; job_start <= 1'b1; hit_latched <= 1'b0; end
        endcase
        if (scan_hit_evt) begin
            hit_latched   <= 1'b1;
            hit_scanned_l <= scan_scanned;
        end
    end

    wire        scan_busy;
    wire        scan_hit;              // held until the next job (scan contract)
    wire [31:0] scan_nonce;
    wire [255:0] scan_digest;
    wire [31:0] scan_scanned;
    sha256d_scan_lanes #(.LANES(LANES)) scan (
        .clk(clk_core), .rst(scan_rst), .job_start(job_start),
        .job_mid(rx_mid), .job_tail(rx_tail), .job_nonce0(rx_n0),
        .job_tgt(rx_tgt),
        .busy(scan_busy), .hit(scan_hit), .hit_nonce(scan_nonce),
        .hit_digest(scan_digest), .scanned(scan_scanned)
    );
    wire scan_hit_evt = scan_hit & ~hit_latched;

    // -------------------------------------------------------- reply requests
    reg hit_pend = 0, ack_pend = 0, stat_pend = 0;
    reg [31:0] stat_cnt = 0;   // 32 bit: STAT_CYC exceeds 2^25 at high core clocks
    reg        stat_tick;
    always @(posedge clk_core) begin
        stat_tick <= 0;
        if (stat_cnt >= STAT_CYC - 1) begin stat_cnt <= 0; stat_tick <= 1; end
        else stat_cnt <= stat_cnt + 1'b1;
    end
    // (pend flags are set inside the TX always - one driver per reg)

    // ------------------------------------------------------------- TX engine
    // one frame at a time; build when idle (priority hit > ack > stat).  The
    // checksum is appended as payload byte [payload_len] so the sender just
    // streams top_n = payload_len+2 bytes with byte 0 = opcode.  tvec keeps
    // 41 byte slots: byte k at tvec[8*(40-k) +: 8].
    reg [8*41-1:0] tvec = 0;
    reg [7:0] top_op, top_n;
    reg [1:0] txst = 0;                // 0 build, 1 send
    reg [7:0] idx;
    reg       tx_start = 0, tx_busy, tx_done;
    reg       ack_go, hit_go, stat_go; // one-cycle build strobes

    function [7:0] cks_of;             // over opcode + payload bytes 0..len-1
        input [7:0] op; input [7:0] len;
        integer i; reg [7:0] s;
        begin
            s = op;
            for (i = 0; i < len; i = i + 1) s = s + tvec[8*(40-i) +: 8];
            cks_of = (~s) + 1'b1;
        end
    endfunction

    wire [15:0] temp16;

    integer bi;
    always @(posedge clk_core) begin
        ack_go <= 0; hit_go <= 0; stat_go <= 0;
        tx_start <= 0;
        if (rst) txst <= 2'd0;
        case (txst)
            2'd0: begin
                // no build while a just-built frame is arming (go strobes are
                // the one-cycle-old build; building now would clobber top_op)
                if (!(hit_go | ack_go | stat_go)) begin
                if (hit_pend) begin
                    hit_pend <= 0; hit_go <= 1;
                    top_op <= OP_HIT; top_n <= 8'd42;
                    tvec[8*40 +: 8] <= scan_nonce[7:0];
                    tvec[8*39 +: 8] <= scan_nonce[15:8];
                    tvec[8*38 +: 8] <= scan_nonce[23:16];
                    tvec[8*37 +: 8] <= scan_nonce[31:24];
                    for (bi = 0; bi < 32; bi = bi + 1)      // digest, MSB byte 1st
                        tvec[8*(36 - bi) +: 8] <= scan_digest[8*(31 - bi) +: 8];
                    tvec[8*4 +: 8] <= hit_scanned_l[31:24];
                    tvec[8*3 +: 8] <= hit_scanned_l[23:16];
                    tvec[8*2 +: 8] <= hit_scanned_l[15:8];
                    tvec[8*1 +: 8] <= hit_scanned_l[7:0];
                end else if (ack_pend) begin
                    ack_pend <= 0; ack_go <= 1;
                    top_op <= OP_ACK; top_n <= 8'd6;
                    tvec[8*40 +: 8] <= ack_n0[7:0];
                    tvec[8*39 +: 8] <= ack_n0[15:8];
                    tvec[8*38 +: 8] <= ack_n0[23:16];
                    tvec[8*37 +: 8] <= ack_n0[31:24];
                end else if (stat_pend) begin
                    stat_pend <= 0; stat_go <= 1;
                    top_op <= OP_STAT; top_n <= 8'd9;
                    tvec[8*40 +: 8] <= {6'b0, hit_latched, scan_busy};
                    tvec[8*39 +: 8] <= scan_scanned[31:24];
                    tvec[8*38 +: 8] <= scan_scanned[23:16];
                    tvec[8*37 +: 8] <= scan_scanned[15:8];
                    tvec[8*36 +: 8] <= scan_scanned[7:0];
                    tvec[8*35 +: 8] <= temp16[15:8];
                    tvec[8*34 +: 8] <= temp16[7:0];
                end
                end   // end "no build while arming" guard
                // the checksum byte lives at payload slot [len], one cycle
                // later (reads the payload the edge above just wrote)
                if (ack_go)  tvec[8*36 +: 8] <= cks_of(OP_ACK,  8'd4);   // slot 4
                if (hit_go)  tvec[8*0  +: 8] <= cks_of(OP_HIT,  8'd40);  // slot 40
                if (stat_go) tvec[8*33 +: 8] <= cks_of(OP_STAT, 8'd7);   // slot 7
                // start the first byte the cycle after the build completes
                if (hit_go | ack_go | stat_go) begin
                    idx <= 0; txst <= 2'd1; tx_start <= 1;
                end
            end
            2'd1: if (tx_done) begin
                      if (idx == top_n) txst <= 2'd0;      // last cks byte out
                      else begin
                          idx <= idx + 1'b1;
                          tx_start <= 1;
                      end
                  end
        endcase
        // pend set/clear, single driver: placed after the case so a set on the
        // same edge as a build-clear survives (last non-blocking write wins)
        if (scan_hit_evt)          hit_pend  <= 1;
        if (job_evt)               ack_pend  <= 1;
        if (stat_tick | statreq_evt) stat_pend <= 1;
    end

    // wire byte 0 = sync 0xA5, byte 1 = opcode, bytes 2..top_n = payload
    // slots 0..payload_len (the last slot holds the checksum).  top_n =
    // payload_len + 2, and the frame is top_n + 1 bytes (idx 0..top_n).
    wire [7:0] frame_byte = (idx == 8'd0) ? 8'hA5
                           : (idx == 8'd1) ? top_op
                                           : tvec[8*(42 - idx) +: 8];

    uart_tx #(.DIV(UART_DIV)) utx (
        .clk(clk_core), .rst(rst), .start(tx_start), .byte_i(frame_byte),
        .busy(tx_busy), .done(tx_done), .txd(uart_txd)
    );

    // ------------------------------------------------------------------ LEDs
    reg [19:0] blink = 0;
    always @(posedge clk_core) blink <= blink + 1;
    reg rx_act = 0, tx_act = 0;
    always @(posedge clk_core) begin
        rx_act <= byte_stb ? 1'b1 : (rx_act & blink[18]);
        tx_act <= tx_start ? 1'b1 : (tx_act & blink[18]);
    end
    assign led[0] = hit_latched;
    assign led[1] = scan_busy & blink[19];
    assign led[2] = rx_act;
    assign led[3] = tx_act;

`ifdef SIMULATION
    assign temp16 = 16'h0000;
`else
    generate if (!HAS_XADC) begin : g_notemp
        assign temp16 = 16'h0000;
    end else begin : g_xadc
        // XADC standalone: DRP-init for single-channel temperature, 1 ms
        // CONVST one-shots in the 50 MHz domain, result handed over on a
        // slow toggle (1 ms updates vs ~80 ns capture - enormous margin).
        reg [15:0] temp_hold = 0;
        reg        tog = 0;
        wire [15:0] x_do;  wire x_eoc;
        reg [3:0]  xaddr; reg [15:0] xdi; reg x_dwe, x_den, x_rst, convst;
        reg [15:0] div1ms = 0;
        reg [2:0]  st = 0;
        always @(posedge clk50) begin
            x_dwe <= 0; x_den <= 0; convst <= 0;
            if (div1ms != 0) div1ms <= div1ms - 1'b1;
            case (st)
                3'd0: begin x_rst <= 1; div1ms <= 16'd50; st <= 3'd1; end
                3'd1: if (div1ms == 0) begin x_rst <= 0; st <= 3'd2; end
                3'd2: begin                    // 0x00 <- 0x0000: single ch, temp
                    x_dwe <= 1; x_den <= 1; xaddr <= 4'h0; xdi <= 16'h0000;
                    st <= 3'd3;
                end
                3'd3: begin                    // 0x01 <- 0x1000: no avg, cont off
                    x_dwe <= 1; x_den <= 1; xaddr <= 4'h1; xdi <= 16'h1000;
                    div1ms <= 16'd50000; st <= 3'd4;
                end
                3'd4: if (div1ms == 0) begin convst <= 1; st <= 3'd5; end
                3'd5: if (x_eoc) begin x_den <= 1; xaddr <= 4'h0; st <= 3'd6; end
                3'd6: begin
                    temp_hold <= x_do; tog <= ~tog;
                    div1ms <= 16'd12500; st <= 3'd4;
                end
            endcase
        end
        XADC xadc (
            .DCLKIN(clk50), .CONVST(convst), .EOC(x_eoc), .RESET(x_rst),
            .DADDR(xaddr), .DI(xdi), .DWE(x_dwe), .DEN(x_den),
            .DO(x_do), .DRDY(),
            .VP(), .VN()
        );
        reg [2:0] sync;
        always @(posedge clk_core) sync <= {sync[1:0], tog};
        assign temp16 = temp_hold;
    end
    endgenerate
`endif
endmodule
`default_nettype wire
