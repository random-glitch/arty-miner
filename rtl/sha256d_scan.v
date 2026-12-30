// Nonce scanner: given a job (midstate, 12-byte block-2 tail, start nonce,
// 256-bit target as a big-endian number), drive one sha256_compress through
// the two compressions per nonce (block 2 from the midstate, then the digest
// + padding from the IV) and byte-reversed-compare the result against the
// target.  Stops on the first hit; hit stays asserted until the next job.
//
// Throughput: 2*(64/U) + ~3 clocks per nonce.
`default_nettype none
module sha256d_scan #(
    parameter U = 8
) (
    input  wire         clk,
    input  wire         rst,
    // job
    input  wire         job_start,      // 1-cycle pulse when !busy
    input  wire [255:0] job_mid,        // midstate words {a..h}
    input  wire [95:0]  job_tail,       // header bytes 64..75, byte 64 top
    input  wire [31:0]  job_nonce0,
    input  wire [255:0] job_tgt,        // hash-number form (BE integer)
    // status
    output wire         busy,
    output reg          hit,
    output reg  [31:0]  hit_nonce,
    output reg  [255:0] hit_digest,     // digest words {a..h} at the hit
    output reg  [31:0]  scanned         // nonces tried this job
);
    localparam S_IDLE = 2'd0, S_INNER = 2'd1, S_OUTER = 2'd2;

    reg [1:0]         st;
    reg [255:0]       mid_r, tgt_r;
    reg [95:0]        tail_r;
    reg [31:0]        nonce;
    reg               comp_start;
    wire              comp_busy, comp_done;
    wire [255:0]      comp_state;

    // block 2 for this nonce: tail | nonce (wire order = byte-swapped u32) |
    // 0x80 | zeros | length 640
    wire [31:0] nbs = {nonce[7:0], nonce[15:8], nonce[23:16], nonce[31:24]};
    wire [511:0] blk_inner = {tail_r, nbs, 32'h8000_0000,
                              320'd0, 32'h0000_0280};
    // outer block: inner digest | 0x80 | zeros | length 256
    wire [511:0] blk_outer = {comp_state, 32'h8000_0000,
                              32'd0, 32'd0, 32'd0, 32'd0, 32'd0, 32'd0,
                              32'h0000_0100};
    wire [255:0] iv = {32'h6A09E667, 32'hBB67AE85, 32'h3C6EF372, 32'hA54FF53A,
                      32'h510E527F, 32'h9B05688C, 32'h1F83D9AB, 32'h5BE0CD19};

    sha256_compress #(.U(U)) core (
        .clk(clk), .rst(rst), .start(comp_start),
        .state_i(st == S_OUTER ? iv : mid_r),
        .block_i(st == S_OUTER ? blk_outer : blk_inner),
        .busy(comp_busy), .done(comp_done), .state_o(comp_state)
    );

    // hash number = digest wire bytes reversed = byte-reverse of the packed
    // word vector; compare as an unsigned BE integer
    genvar b;
    wire [255:0] hashnum;
    generate
        for (b = 0; b < 32; b = b + 1)
            assign hashnum[8*b +: 8] = comp_state[8*(31 - b) +: 8];
    endgenerate

    assign busy = (st != S_IDLE);

    always @(posedge clk) begin
        if (rst) begin
            st      <= S_IDLE;
            hit     <= 1'b0;
            scanned <= 32'd0;
        end else begin
            comp_start <= 1'b0;
            case (st)
            S_IDLE: if (job_start) begin
                mid_r   <= job_mid;
                tail_r  <= job_tail;
                tgt_r   <= job_tgt;
                nonce   <= job_nonce0;
                scanned <= 32'd0;
                hit     <= 1'b0;
                comp_start <= 1'b1;   // inner pass, first nonce
                st      <= S_INNER;
            end
            S_INNER: if (comp_done) begin
                comp_start <= 1'b1;   // outer pass on comp_state (inner digest)
                st <= S_OUTER;
            end
            S_OUTER: if (comp_done) begin
                scanned <= scanned + 1;
                if (hashnum <= tgt_r) begin
                    hit        <= 1'b1;
                    hit_nonce  <= nonce;
                    hit_digest <= comp_state;
                    st         <= S_IDLE;
                end else begin
                    nonce      <= nonce + 1;
                    comp_start <= 1'b1;   // inner pass, next nonce
                    st         <= S_INNER;
                end
            end
            endcase
        end
    end
endmodule
`default_nettype wire
