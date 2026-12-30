// One SHA-256 round, combinational (FIPS 180-4 6.2.2).
// The round constants K and schedule word W come from the parent's rotating
// register banks; this module is pure logic so U of them can be chained.
`default_nettype none
module sha256_round (
    input  wire [31:0] a, b, c, d, e, f, g, h,
    input  wire [31:0] k, w,
    output wire [31:0] a_o, e_o
);
    function [31:0] rotr(input [31:0] x, input [4:0] n);
        rotr = (x >> n) | (x << (32 - n));
    endfunction

    wire [31:0] S1   = rotr(e, 6'd6) ^ rotr(e, 6'd11) ^ rotr(e, 6'd25);
    wire [31:0] ch   = (e & f) ^ (~e & g);
    wire [31:0] t1   = h + S1 + ch + k + w;
    wire [31:0] S0   = rotr(a, 6'd2) ^ rotr(a, 6'd13) ^ rotr(a, 6'd22);
    wire [31:0] maj  = (a & b) ^ (a & c) ^ (b & c);
    wire [31:0] t2   = S0 + maj;

    assign a_o = t1 + t2;
    assign e_o = d + t1;
endmodule
`default_nettype wire
