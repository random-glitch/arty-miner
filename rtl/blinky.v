// Phase-0 bring-up top: 100 MHz clock -> ~1.5 Hz heartbeat on LED0.
// Done condition: compiles through the whole open flow and blinks on the board.
`default_nettype none
module blinky (
    input  wire clk100,
    output wire led
);
    reg [25:0] cnt = 26'd0;
    always @(posedge clk100) cnt <= cnt + 26'd1;
    assign led = cnt[25];
endmodule
