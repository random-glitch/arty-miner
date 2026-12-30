// Testbench for sha256d_scan over golden-vector and fuzz tables.
// Build & run (from repo root):
//   iverilog -g2012 -Irtl -o /tmp/tb_scan sim/tb_scan.v rtl/sha256_round.v \
//       rtl/sha256_compress.v rtl/sha256d_scan.v
//   /tmp/tb_scan +CASES=sim/cases.tbl
// The table format is documented in scripts/gen_sim_vectors.py.
`timescale 1ns/1ps
`default_nettype none
module tb_scan;
    parameter LANES = 8;

    reg clk = 0, rst = 0;
    always #5 clk = ~clk;

    reg          job_start = 0;
    reg  [255:0] job_mid = 0;
    reg  [95:0]  job_tail = 0;
    reg  [31:0]  job_nonce0 = 0;
    reg  [255:0] job_tgt = 0;
    wire         busy, hit;
    wire [31:0]  hit_nonce, scanned;
    wire [255:0] hit_digest;

    sha256d_scan_lanes #(.LANES(LANES)) dut (
        .clk, .rst, .job_start, .job_mid, .job_tail, .job_nonce0, .job_tgt,
        .busy, .hit, .hit_nonce, .hit_digest, .scanned
    );

    // byte-reverse the digest words into hash-number form for comparison
    integer b;
    reg [255:0] digest_num;
    always @(*)
        for (b = 0; b < 32; b = b + 1)
            digest_num[8*b +: 8] = hit_digest[8*(31-b) +: 8];

    reg [255:0] mids   [0:4095];
    reg [95:0]  tails  [0:4095];
    reg [31:0]  n0s    [0:4095];
    reg [255:0] tgts   [0:4095];
    reg [31:0]  expns  [0:4095];
    reg [255:0] expds  [0:4095];
    integer ncase = 0, i, fd, rc, timeout;
    integer fails = 0;
    string fname;

    initial begin
        if (!$value$plusargs("CASES=%s", fname)) begin
            $display("FAIL: pass +CASES=sim/cases.tbl");
            $finish;
        end
        fd = $fopen(fname, "r");
        if (fd == 0) begin
            $display("FAIL: cannot open %s", fname);
            $finish;
        end
        while ($fscanf(fd, "%h %h %h %h %h %h",
                       mids[ncase], tails[ncase], n0s[ncase], tgts[ncase],
                       expns[ncase], expds[ncase]) == 6)
            ncase = ncase + 1;
        $fclose(fd);
        $display("%0d cases from %s (LANES=%0d)", ncase, fname, LANES);

        rst = 1; repeat (3) @(posedge clk); rst = 0;

        for (i = 0; i < ncase; i = i + 1) begin
            @(posedge clk);
            job_mid    <= mids[i];
            job_tail   <= tails[i];
            job_nonce0 <= n0s[i];
            job_tgt    <= tgts[i];
            job_start  <= 1;
            @(posedge clk);
            job_start <= 0;
            timeout = 0;
            while (!dut.busy && timeout == 0) @(posedge clk);  // let it start
            while (!hit && timeout < 400000) begin
                @(posedge clk);
                timeout = timeout + 1;
            end
            if (!hit)
                $display("FAIL case %0d: timeout after %0d clocks", i, timeout);
            else if (hit_nonce !== expns[i])
                $display("FAIL case %0d: nonce %h != %h", i, hit_nonce, expns[i]);
            else if (digest_num !== expds[i])
                $display("FAIL case %0d: digest %h != %h", i, digest_num, expds[i]);
            else if (scanned !== (expns[i] - n0s[i] + 1))
                $display("FAIL case %0d: scanned %0d != %0d", i, scanned,
                         expns[i] - n0s[i] + 1);
            else begin
                // clear hit for the next case via a dummy... hit clears on the
                // next job_start; count pass
            end
            if (hit && hit_nonce === expns[i] && digest_num === expds[i])
                ; // pass
            else
                fails = fails + 1;
        end
        if (fails == 0)
            $display("PASS: all %0d cases", ncase);
        else
            $display("FAIL: %0d of %0d cases", fails, ncase);
        $finish;
    end
endmodule
`default_nettype wire
