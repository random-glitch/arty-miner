// Minimal UART transmitter: 8N1, LSB first, DIV core-clocks per bit.
// Pulse start while !busy; done pulses with the stop bit complete.
`default_nettype none
module uart_tx #(
    parameter integer DIV = 111
) (
    input  wire       clk,
    input  wire       rst,
    input  wire       start,
    input  wire [7:0] byte_i,
    output reg        busy = 0,
    output reg        done = 0,
    output reg        txd  = 1
);
    reg [7:0]  sh;
    reg [3:0]  bitn;     // 0..7 = data LSB..MSB, 8 = stop, 9 = done tick
    reg [15:0] tout;
    always @(posedge clk) begin
        done <= 0;
        if (rst) begin
            busy <= 0; txd <= 1;
        end else if (!busy) begin
            if (start) begin
                busy <= 1; sh <= byte_i; bitn <= 0;
                tout <= DIV - 1;
                txd  <= 0;                       // start bit begins now
            end
        end else if (tout != 0) begin
            tout <= tout - 1;
        end else begin
            tout <= DIV - 1;
            txd  <= (bitn >= 4'd8) ? 1'b1 : sh[bitn[2:0]];
            if (bitn == 4'd9) begin              // stop bit has held a full DIV
                busy <= 0; done <= 1;
            end else
                bitn <= bitn + 1;
        end
    end
endmodule
`default_nettype wire
