// SHA-256 compression, U rounds computed per clock (U in {4,8,16}; 64/U cycles
// per compression).  One start takes state_i (IV or a midstate) + a 512-bit
// block and returns the FIPS 180-4 6.2.2 result (round state + initial state)
// on state_o with a done pulse.
//
// Microarchitecture notes (deliberate, not accidents):
//  * Round stage s of a cycle needs K[base+s] and W[base+s].  K is a bank of
//    64 constant registers rotated by exactly U per cycle - pure wiring, and U
//    divides 64 so the bank re-aligns itself every compression.
//  * W is a 16-word window.  U <= 16 keeps the window fully loaded at start
//    and fully refreshed by U new words per cycle; the U new words form a
//    combinational chain because W[i] leans on W[i-2] - inherent to the
//    schedule, not an artefact.  (Going past U=16 needs the window pre-filled
//    a cycle early; not worth the complexity until phase 4 has numbers.)
//  * The 8 state words are just delays of the two round outputs, so the chain
//    threads a,e through the U stages and materialises b,c,d,f,g,h only at the
//    cycle boundary (A/E banks, offset +4 so history index -4 maps to reg d).
`include "k_rom.vh"
`default_nettype none
module sha256_compress #(
    parameter U = 8
) (
    input  wire         clk,
    input  wire         rst,
    input  wire         start,        // 1-cycle pulse, only when !busy
    input  wire [255:0] state_i,      // {a,b,c,d,e,f,g,h}, a in the top word
    input  wire [511:0] block_i,      // W0 in the top word (big-endian)
    output wire         busy,
    output reg          done,         // 1-cycle pulse; state_o valid with it
    output wire [255:0] state_o
);
    localparam CYCLES = 64 / U;

    function [31:0] rotr(input [31:0] x, input [4:0] n);
        rotr = (x >> n) | (x << (32 - n));
    endfunction
    function [31:0] sig0(input [31:0] x);
        sig0 = rotr(x, 6'd7) ^ rotr(x, 6'd18) ^ (x >> 3);
    endfunction
    function [31:0] sig1(input [31:0] x);
        sig1 = rotr(x, 6'd17) ^ rotr(x, 6'd19) ^ (x >> 10);
    endfunction

    // K[0] in the TOP word: K_ROM[2047:2016] = 32'h428A2F98.  Value and width
    // checked by scripts/gen_k_rom.py (exact prime cube roots); a bad K passes
    // no vector in sim, but the script is the guard that keeps it honest.
    localparam [2047:0] K_ROM = `K_ROM_VALUE;

    reg  [31:0]  kk  [0:63];
    reg  [31:0]  win [0:15];
    reg  [31:0]  aa, bb, cc, dd, ee, ff, gg, hh;
    reg  [255:0] s0;                    // initial state for the final add
    reg  [3:0]   cyc;                   // 0..CYCLES-1, CYCLES <= 16
    reg          busy_r;

    assign busy = busy_r;

    // W chain: new word k (absolute window index 16+k) from the current window
    // plus the chain prefix.  Indices below 16 stay in the window.  Built as a
    // structural generate chain (continuous assigns): the procedural always@*
    // form reads the neww memory through a loop index, and Icarus' implicit
    // @* sensitivity over variable-indexed memories does not re-evaluate it.
    wire [31:0] neww [0:U-1];
    genvar w;
    generate
        for (w = 0; w < U; w = w + 1) begin : g_w
            localparam M2 = 14 + w, M7 = 9 + w, M15 = 1 + w;
            wire [31:0] m2  = (M2  < 16) ? win[M2]  : neww[M2  - 16];
            wire [31:0] m7  = (M7  < 16) ? win[M7]  : neww[M7  - 16];
            wire [31:0] m15 = (M15 < 16) ? win[M15] : neww[M15 - 16];
            assign neww[w] = sig1(m2) + m7 + sig0(m15) + win[w];
        end
    endgenerate

    wire [31:0] na [0:U-1];
    wire [31:0] ne [0:U-1];
    wire [31:0] A  [0:U+3];
    wire [31:0] E  [0:U+3];
    genvar s;
    generate
        if (U < 4 || U > 16 || (U & (U - 1)) != 0)
            $error("U must be 4, 8 or 16");
        for (s = 0; s < U + 4; s = s + 1) begin : g_bank
            if (s < 4) begin : g_hist          // history comes from the regs
                assign A[s] = (s == 0) ? dd : (s == 1) ? cc :
                              (s == 2) ? bb : aa;
                assign E[s] = (s == 0) ? hh : (s == 1) ? gg :
                              (s == 2) ? ff : ee;
            end else begin : g_chain            // history from this cycle's chain
                assign A[s] = na[s - 4];
                assign E[s] = ne[s - 4];
            end
        end
        for (s = 0; s < U; s = s + 1) begin : g_rounds
            sha256_round r (
                .a   (A[s + 3]), .b   (A[s + 2]),
                .c   (A[s + 1]), .d   (A[s]),
                .e   (E[s + 3]), .f   (E[s + 2]),
                .g   (E[s + 1]), .h   (E[s]),
                .k   (kk[s]),    .w   (win[s]),
                .a_o (na[s]),    .e_o (ne[s])
            );
        end
    endgenerate

    wire last = (cyc == CYCLES - 1);

    integer j;
    always @(posedge clk) begin
        if (rst) begin
            busy_r <= 1'b0;
            done   <= 1'b0;
        end else if (start) begin
            busy_r <= 1'b1;
            done   <= 1'b0;
            cyc    <= 0;
            s0     <= state_i;
            {aa, bb, cc, dd, ee, ff, gg, hh} <= state_i;
            // -:, not +: - the base is the TOP of each word slice (a +: at
            // the vector's MSB runs off the end and yields X)
            for (j = 0; j < 16; j = j + 1)
                win[j] <= block_i[511 - 32*j -: 32];
            for (j = 0; j < 64; j = j + 1)
                kk[j] <= K_ROM[2047 - 32*j -: 32];
        end else if (busy_r) begin
            // rotate the banks by U: rounds of THIS cycle consumed base..+U-1
            for (j = 0; j < 16; j = j + 1)
                win[j] <= (U + j < 16) ? win[U + j] : neww[U + j - 16];
            for (j = 0; j < 64; j = j + 1)
                kk[j] <= kk[(j + U) % 64];
            if (last) begin
                aa <= na[U-1] + s0[255:224];
                bb <= na[U-2] + s0[223:192];
                cc <= na[U-3] + s0[191:160];
                dd <= na[U-4] + s0[159:128];
                ee <= ne[U-1] + s0[127:96];
                ff <= ne[U-2] + s0[95:64];
                gg <= ne[U-3] + s0[63:32];
                hh <= ne[U-4] + s0[31:0];
                busy_r <= 1'b0;
                done   <= 1'b1;
            end else begin
                aa <= na[U-1]; bb <= na[U-2]; cc <= na[U-3]; dd <= na[U-4];
                ee <= ne[U-1]; ff <= ne[U-2]; gg <= ne[U-3]; hh <= ne[U-4];
                cyc <= cyc + 1;
            end
        end else begin
            done <= 1'b0;
        end
    end

    assign state_o = {aa, bb, cc, dd, ee, ff, gg, hh};
endmodule
`default_nettype wire
