# miner_top: clock, 4 status LEDs, FT2232HQ USB-UART pair (Basys3 rev B).
# Pins from constraints/Basys3-Master.xdc: clk W5 (100 MHz), led[0..3]
# U16/E19/U19/V19, RsRx (FTDI->FPGA) B18, RsTx (FPGA->FTDI) A18.
# Same top as the Arty - only this file differs.  Style: one property per
# line, no spaces inside braces (the himbaechel XDC parser asserts on them).
set_property PACKAGE_PIN W5 [get_ports {clk100}]
set_property IOSTANDARD LVCMOS33 [get_ports {clk100}]
set_property PACKAGE_PIN U16 [get_ports {led[0]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[0]}]
set_property PACKAGE_PIN E19 [get_ports {led[1]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[1]}]
set_property PACKAGE_PIN U19 [get_ports {led[2]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[2]}]
set_property PACKAGE_PIN V19 [get_ports {led[3]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[3]}]
set_property PACKAGE_PIN B18 [get_ports {uart_rxd}]
set_property IOSTANDARD LVCMOS33 [get_ports {uart_rxd}]
set_property PACKAGE_PIN A18 [get_ports {uart_txd}]
set_property IOSTANDARD LVCMOS33 [get_ports {uart_txd}]
create_clock -period 10.000 -name clk100 [get_ports {clk100}]
