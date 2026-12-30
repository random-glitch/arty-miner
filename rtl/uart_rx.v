// Minimal UART receiver: 8N1, LSB first, DIV core-clocks per bit.
// Samples at bit centres; frames with a bad start/stop bit are dropped.
// stb pulses for one cycle with byte_i valid.
`default_nettype none
module uart_rx #(
    parameter integer DIV = 111
) (
    input  wire       clk,
    input  wire       rst,
    input  wire       rxd,
    output reg  [7:0] byte_o = 0,
    output reg        stb = 0
);
    reg [1:0]  sync = 2'b11;             // metastability guard
    always @(posedge clk) sync <= {sync[0], rxd};
    wire rx = sync[1];

    reg [15:0] tout;
    reg [3:0]  bitn;                     // 0 = start centre, 1..8 = data bits,
                                         // 9 = stop-bit centre
    reg [7:0]  sh;
    reg        busy = 0;

    always @(posedge clk) begin
        stb <= 0;
        if (rst)
            busy <= 0;
        else if (!busy) begin
            if (!rx) begin                       // start bit edge
                busy <= 1;
                tout <= DIV/2 - 1;               // centre of the start bit
                bitn <= 0;
            end
        end else if (tout != 0) begin
            tout <= tout - 1;
        end else begin
            tout <= DIV - 1;
            if (bitn == 0) begin
                if (rx) busy <= 0;               // false edge, abort
                else    bitn <= bitn + 1;
            end else if (bitn <= 4'd8) begin
                sh <= {rx, sh[7:1]};             // data bits 0..7, LSB first
                bitn <= bitn + 1;
            end else begin                       // stop bit centre
                busy <= 0;
                if (rx) begin                    // valid stop
                    byte_o <= sh;
                    stb    <= 1;
                end
            end
        end
    end
endmodule
`default_nettype wire
