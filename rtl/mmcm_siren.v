// Same beacon, but the uart_tx runs off the MMCM's CLKOUT0 (800/64 = 12.5 MHz,
// DIV=109 -> 114.7 kbaud, -0.45 %).  If 0x55 arrives, the MMCM+BUFG path that
// miner_top depends on is alive on this board.
`default_nettype none
module mmcm_siren (
    input  wire clk100,
    output wire uart_txd
);
    wire clkfb, m0;
    MMCME2_BASE #(
        .BANDWIDTH("OPTIMIZED"),
        .CLKFBOUT_MULT_F(8.0),
        .CLKIN1_PERIOD(10.0),
        .CLKOUT0_DIVIDE_F(64.0),
        .CLKOUT1_DIVIDE(16), .CLKOUT2_DIVIDE(1), .CLKOUT3_DIVIDE(1),
        .CLKOUT4_DIVIDE(1), .CLKOUT5_DIVIDE(1), .CLKOUT6_DIVIDE(1),
        .CLKOUT0_DUTY_CYCLE(50.0), .CLKOUT1_DUTY_CYCLE(50.0),
        .CLKOUT2_DUTY_CYCLE(50.0), .CLKOUT3_DUTY_CYCLE(50.0),
        .CLKOUT4_DUTY_CYCLE(50.0), .CLKOUT5_DUTY_CYCLE(50.0),
        .CLKOUT6_DUTY_CYCLE(50.0)
    ) mmcm (
        .CLKIN1(clk100), .PWRDWN(1'b0), .RST(1'b0),
        .CLKOUT0(m0), .CLKOUT0B(), .CLKOUT1(), .CLKOUT1B(),
        .CLKOUT2(), .CLKOUT2B(), .CLKOUT3(), .CLKOUT3B(), .CLKOUT4(),
        .CLKOUT5(), .CLKOUT6(),
        .CLKFBOUT(clkfb), .CLKFBIN(clkfb), .LOCKED()
    );
    wire clk_core;
    BUFG bufg_core (.I(m0), .O(clk_core));

    reg [23:0] gap = 0;
    reg        start = 0;
    wire       busy, done;
    always @(posedge clk_core) begin
        start <= 0;
        if (gap >= 24'd3125000) begin        // 0.25 s at 12.5 MHz
            gap <= 0;
            if (!busy) start <= 1;
        end else
            gap <= gap + 1'b1;
    end

    uart_tx #(.DIV(109)) t (
        .clk(clk_core), .rst(1'b0), .start(start), .byte_i(8'h55),
        .busy(busy), .done(done), .txd(uart_txd)
    );
endmodule
`default_nettype wire
