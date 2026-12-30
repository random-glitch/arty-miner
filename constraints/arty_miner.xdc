# miner_top: clock, 4 status LEDs, FT2232H USB-UART pair.
# Pins from constraints/Arty-A7-35-Master.xdc (Digilent master, archived).
# uart naming from the board's side: uart_txd_in is FTDI->FPGA, so it feeds
# our uart_rxd; uart_rxd_out is FPGA->FTDI, driven by our uart_txd.
# Style: one property per line, no spaces inside braces - the himbaechel XDC
# parser asserts on spaces inside { } targets and -dict spacing is untested.
set_property PACKAGE_PIN E3 [get_ports {clk100}]
set_property IOSTANDARD LVCMOS33 [get_ports {clk100}]
set_property PACKAGE_PIN H5 [get_ports {led[0]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[0]}]
set_property PACKAGE_PIN J5 [get_ports {led[1]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[1]}]
set_property PACKAGE_PIN T9 [get_ports {led[2]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[2]}]
set_property PACKAGE_PIN T10 [get_ports {led[3]}]
set_property IOSTANDARD LVCMOS33 [get_ports {led[3]}]
set_property PACKAGE_PIN A9 [get_ports {uart_rxd}]
set_property IOSTANDARD LVCMOS33 [get_ports {uart_rxd}]
set_property PACKAGE_PIN D10 [get_ports {uart_txd}]
set_property IOSTANDARD LVCMOS33 [get_ports {uart_txd}]
create_clock -period 10.000 -name clk100 [get_ports {clk100}]
