// Constant-job hardware probe (phase-4 bring-up aid): feeds the genesis job
// into sha256d_scan with no UART, so LED behaviour alone proves the hash core
// runs on real silicon.  LED0 = hit (the FPGA finding the golden nonce on
// hardware); LED1 = ~0.75 Hz heartbeat while scanning, then LED0 on / LED1
// off is the good frame.
//
// Clocking: P&R measures the core at ~14-16 MHz max (serial round chain plus
// the 256-bit ripple compare - see PLAN risks), so the 100 MHz board clock has
// to come down.  MMCME2_BASE: VCO = 100 x 8 = 800 MHz, CLKOUT0 = /128 =
// 6.25 MHz, 2.2x margin under the worst measured path.  nextpnr derives the
// VCO/output frequencies from the cell parameters (pack_clocking.cc), so the
// XDC only constrains the 100 MHz input.  iverilog gets a behavioural stub
// (rtl/xilinx_mmcm_sim.v) via +define+SIMULATION.
`default_nettype none
module probe_genesis #(
    parameter U = 8   // rounds per clock; sweep for the fmax-vs-U curve
) (
    input  wire clk100,
    output wire led0_hit,
    output wire led1_run
);
    // vectors/genesis.json, as scanned by tb_scan (mid | 12-byte tail |
    // start_nonce | target); regenerating: scripts/gen_sim_vectors.py
    localparam [255:0] MID  = 256'hbc909a336358bff090ccac7d1e59caa8c3c8d8e94f0103c896b187364719f91b;
    localparam [95:0]  TAIL = 96'h4b1e5e4a29ab5f49ffff001d;
    localparam [31:0]  N0   = 32'h7c2baaf1;
    localparam [255:0] TGT  = 256'h00000000ffff0000000000000000000000000000000000000000000000000000;

    wire clk_core;
`ifdef SIMULATION
    mmcm_stub #(.DIV(1)) mmcm (.clk_i(clk100), .clk_o(clk_core));  // testbench
`else
    wire clkfb, mmcm_out;
    MMCME2_BASE #(
        .BANDWIDTH("OPTIMIZED"),
        .CLKFBOUT_MULT_F(8.0),      // VCO 800 MHz
        .CLKIN1_PERIOD(10.0),       // 100 MHz in; nextpnr derives the rest
        .CLKOUT0_DIVIDE_F(128.0),   // 6.25 MHz core
        .CLKOUT1_DIVIDE(1), .CLKOUT2_DIVIDE(1), .CLKOUT3_DIVIDE(1),
        .CLKOUT4_DIVIDE(1), .CLKOUT5_DIVIDE(1), .CLKOUT6_DIVIDE(1),
        .CLKOUT1_DUTY_CYCLE(50.0), .CLKOUT2_DUTY_CYCLE(50.0),
        .CLKOUT3_DUTY_CYCLE(50.0), .CLKOUT4_DUTY_CYCLE(50.0),
        .CLKOUT5_DUTY_CYCLE(50.0), .CLKOUT6_DUTY_CYCLE(50.0),
        .CLKOUT0_DUTY_CYCLE(50.0)
    ) mmcm (
        .CLKIN1(clk100), .PWRDWN(1'b0), .RST(1'b0),
        .CLKOUT0(mmcm_out), .CLKOUT0B(), .CLKOUT1(), .CLKOUT1B(),
        .CLKOUT2(), .CLKOUT2B(), .CLKOUT3(), .CLKOUT3B(), .CLKOUT4(),
        .CLKOUT5(), .CLKOUT6(),
        .CLKFBOUT(clkfb), .CLKFBIN(clkfb), .LOCKED()
    );
    BUFG bufg_core (.I(mmcm_out), .O(clk_core));
`endif

    // saturating warm-up on the core clock: reset for the first ~10 ms,
    // one-shot job injection after
    reg [23:0] warm = 0;
    reg        rst = 1, start = 0;
    always @(posedge clk_core) begin
        if (!warm[23]) warm <= warm + 1'b1;
        rst   <= ~(|warm[23:16]);   // 1 while warm < 65536, then pinned 0
        start <= (warm == 24'd200000);
    end

    wire busy, hit;
    sha256d_scan #(.U(U)) scan (
        .clk(clk_core), .rst(rst), .job_start(start),
        .job_mid(MID), .job_tail(TAIL), .job_nonce0(N0), .job_tgt(TGT),
        .busy(busy), .hit(hit), .hit_nonce(), .hit_digest(), .scanned()
    );
    reg [19:0] blink = 0;
    always @(posedge clk_core) blink <= blink + 1;
    assign led0_hit = hit;
    assign led1_run = busy & blink[19];   // ~0.75 Hz at 6.25 MHz
endmodule
`default_nettype wire
