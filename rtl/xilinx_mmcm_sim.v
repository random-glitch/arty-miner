// iverilog stand-in for the MMCM+BUFG pair (tops built +define+SIMULATION).
// DIV<=1 is a true wire pass-through (core runs at the tb clock); DIV>1 is a
// behavioural divider (clk_o = clk_i/(2*DIV)) for clock-ratio experiments.
module mmcm_stub #(
    parameter DIV = 1
) (
    input  wire clk_i,
    output wire clk_o
);
    generate if (DIV > 1) begin : g_div
        reg clk_r = 0;
        reg [$clog2(DIV)-1:0] c = 0;
        always @(posedge clk_i) begin
            if (c == DIV-1) begin
                c     <= 0;
                clk_r <= ~clk_r;
            end else
                c <= c + 1'b1;
        end
        assign clk_o = clk_r;
    end else begin : g_pass
        assign clk_o = clk_i;
    end endgenerate
endmodule
