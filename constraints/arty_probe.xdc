# probe_genesis: E3/H5 from the Digilent master XDC (archived in constraints/);
# LED1 is G4.  No-space braces: the himbaechel XDC parser asserts on "{ x }".
set_property PACKAGE_PIN E3 [get_ports {clk100}]
set_property IOSTANDARD LVCMOS33 [get_ports {clk100}]
set_property PACKAGE_PIN H5 [get_ports {led0_hit}]
set_property IOSTANDARD LVCMOS33 [get_ports {led0_hit}]
set_property PACKAGE_PIN G4 [get_ports {led1_run}]
set_property IOSTANDARD LVCMOS33 [get_ports {led1_run}]
create_clock -period 10.000 -name clk100 [get_ports clk100]
