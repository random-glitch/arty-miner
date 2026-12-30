// Bench beacon, no MMCM and no core clock: a BUFG'd 100 MHz drives uart_tx
// (DIV=868 -> exactly 115200) which repeats byte 0x55 every ~0.1 s.  Proves
// D10 -> FTDI -> ttyUSB1 is alive independent of everything else.  0x55 on
// 115200 is a 57.6 kHz square wave if you ever need to scope it.
`default_nettype none
module uart_siren (
    input  wire clk100,
    output wire uart_txd
);
    wire clk;
    BUFG bufg (.I(clk100), .O(clk));

    reg [26:0] gap = 0;
    reg        start = 0;
    wire       busy, done;
    always @(posedge clk) begin
        start <= 0;
        if (gap >= 27'd25000000) begin       // 0.25 s between bytes
            gap <= 0;
            if (!busy) start <= 1;
        end else
            gap <= gap + 1'b1;
    end

    uart_tx #(.DIV(868)) t (
        .clk(clk), .rst(1'b0), .start(start), .byte_i(8'h55),
        .busy(busy), .done(done), .txd(uart_txd)
    );
endmodule
`default_nettype wire
