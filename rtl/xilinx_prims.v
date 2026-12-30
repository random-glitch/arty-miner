// Blackbox declarations for Xilinx primitives yosys' cells_sim does not carry
// (MMCME2_BASE).  synth_xilinx keeps the instance; nextpnr's xilinx uarch
// knows the cell (it upgrades MMCME2_BASE to ADV in pack_clocking.cc) and
// derives the VCO/output frequencies from the parameters, so the XDC only has
// to create_clock on the 100 MHz input.
(* blackbox *)
module MMCME2_BASE #(
    parameter BANDWIDTH = "OPTIMIZED",
    parameter real CLKFBOUT_MULT_F = 5.0,
    parameter CLKFBOUT_PHASE = 0.0,
    parameter CLKIN1_PERIOD = 0.0,
    parameter real CLKOUT0_DIVIDE_F = 1.0,
    parameter CLKOUT0_DUTY_CYCLE = 0.5,
    parameter CLKOUT0_PHASE = 0.0,
    parameter integer CLKOUT1_DIVIDE = 1,
    parameter integer CLKOUT2_DIVIDE = 1,
    parameter integer CLKOUT3_DIVIDE = 1,
    parameter integer CLKOUT4_DIVIDE = 1,
    parameter integer CLKOUT5_DIVIDE = 1,
    parameter integer CLKOUT6_DIVIDE = 1,
    parameter CLKOUT1_DUTY_CYCLE = 0.5,
    parameter CLKOUT2_DUTY_CYCLE = 0.5,
    parameter CLKOUT3_DUTY_CYCLE = 0.5,
    parameter CLKOUT4_DUTY_CYCLE = 0.5,
    parameter CLKOUT5_DUTY_CYCLE = 0.5,
    parameter CLKOUT6_DUTY_CYCLE = 0.5,
    parameter CLKOUT1_PHASE = 0.0,
    parameter CLKOUT2_PHASE = 0.0,
    parameter CLKOUT3_PHASE = 0.0,
    parameter CLKOUT4_PHASE = 0.0,
    parameter CLKOUT5_PHASE = 0.0,
    parameter CLKOUT6_PHASE = 0.0,
    parameter real CLKOUT4_CASCADE = 0.0,
    parameter integer DIVCLK_DIVIDE = 1,
    parameter REF_JITTER1 = 0.0,
    parameter STARTUP_WAIT = "FALSE"
) (
    output CLKOUT0, CLKOUT0B, CLKOUT1, CLKOUT1B, CLKOUT2, CLKOUT2B,
    output CLKOUT3, CLKOUT3B, CLKOUT4, CLKOUT5, CLKOUT6,
    output CLKFBOUT, CLKFBOUTB, LOCKED,
    input CLKIN1, PWRDWN, RST, CLKFBIN
);
endmodule

// On-die XADC (only the ports miner_top's temp sensor FSM touches; instantia-
// tion is by name so nextpnr's xilinx uarch resolves the real cell).
(* blackbox *)
module XADC (
    input  wire        DCLKIN,
    input  wire        RESET,
    input  wire        CONVST,
    input  wire [3:0]  DADDR,
    input  wire [15:0] DI,
    input  wire        DWE,
    input  wire        DEN,
    output wire [15:0] DO,
    output wire        DRDY,
    output wire        EOC,
    input  wire        VP,
    input  wire        VN
);
endmodule
