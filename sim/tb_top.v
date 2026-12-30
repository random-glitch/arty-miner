// Phase-3 done-condition test: drive miner_top over modelled UART with the
// genesis JOB (docs/protocol.md) and check ACK / HIT / STAT come back with
// correct fields and checksums.  SIMULATION passes the clock through
// (mmcm_stub), so the core runs at clk100 and UART bits are UART_DIV clk100.
//
//   iverilog -g2012 -Irtl -o build/tb_top \
//     -DSTAT_CYC=... etc via -P won't reach parameter overrides cleanly:
//   vvp build/tb_top
`timescale 1ns/1ps
module tb_top;   // compile with -DSIMULATION (mmcm_stub pass-through)
    parameter LANES    = 8;
    parameter UART_DIV = 16;               // bit period in clk100 cycles
    parameter STAT_CYC = 5000;             // fast auto-STAT for the test

    localparam [255:0] MID  = 256'hbc909a336358bff090ccac7d1e59caa8c3c8d8e94f0103c896b187364719f91b;
    localparam [95:0]  TAIL = 96'h4b1e5e4a29ab5f49ffff001d;
    localparam [31:0]  N0   = 32'h7c2baaf1;
    localparam [31:0]  HITN = 32'h7c2bac1d;
    localparam [255:0] TGT  = 256'h00000000ffff0000000000000000000000000000000000000000000000000000;
    // double-SHA256 of the genesis header, hashlib byte order (6fe28c0a..)
    localparam [255:0] HASH = 256'h6fe28c0ab6f1b372c1a6a246ae63f74f931e8365e15a089c68d6190000000000;

    reg clk = 0;
    always #5 clk = ~clk;                  // 100 MHz == core clock in sim
    reg  rx_line = 1;
    wire tx_line;
    wire [3:0] led;

    miner_top #(.LANES(LANES), .UART_DIV(UART_DIV), .STAT_CYC(STAT_CYC), .HAS_XADC(0))
        dut (.clk100(clk), .uart_rxd(rx_line), .uart_txd(tx_line), .led(led));

    localparam integer BITNS = UART_DIV * 10;   // clk period is 10 ns

    // ------------------------------------------------------------- host TX
    task send_byte(input [7:0] b);
        integer k;
        begin
            rx_line = 0;  #(BITNS);
            for (k = 0; k < 8; k = k + 1) begin rx_line = b[k]; #(BITNS); end
            rx_line = 1;  #(BITNS);
        end
    endtask

    reg [7:0] pkt [0:82];
    integer plen;
    task send_frame(input [7:0] op, input integer n);   // pkt[0..n-2] set; cks added
        integer i; reg [7:0] s;
        begin
            s = op;                          // sync byte is NOT summed (spec)
            for (i = 2; i < n - 1; i = i + 1) s = s + pkt[i];
            pkt[n-1] = (~s) + 1'b1;
            for (i = 0; i < n; i = i + 1) send_byte(pkt[i]);
        end
    endtask

    // ------------------------------------------------------------- host RX
    // parses device frames into checker state; bad stop or cks raises a flag.
    integer saw_ack = 0, saw_hit = 0, nstat = 0, cks_bad = 0, parse_bad = 0;
    reg [7:0]  fop, pay [0:41];
    reg [31:0] ack_nonce;
    reg [31:0] hit_nonce;
    reg [255:0] hit_hash;
    reg [31:0] hit_scanned;
    reg [7:0]  stat_status;
    initial begin : mon
        integer k; reg [7:0] b, s, need, flen; reg [1:0] st;
        st = 0;
        forever begin
            @(negedge tx_line);
            #(BITNS/2);
            if (tx_line !== 1'b0) begin end        // glitch
            else begin
                for (k = 0; k < 8; k = k + 1) begin
                    #(BITNS); b[k] = tx_line;
                end
                #(BITNS);
                if (tx_line !== 1'b1) begin
                    st = 0;                        // desync -> resync
                end else begin
                    if (st == 0) begin
                        if (b == 8'hA5) st = 1;
                    end else if (st == 1) begin
                        fop = b; s = b;
                        case (b)
                            8'h83: begin need = 4;  flen = 4;  st = 2; end
                            8'h81: begin need = 40; flen = 40; st = 2; end
                            8'h82: begin need = 7;  flen = 7;  st = 2; end
                            default: begin st = 0; parse_bad = parse_bad + 1; end
                        endcase
                    end else begin                 // payload / checksum
                        if (need != 0) begin
                            pay[flen - need] = b; s = s + b; need = need - 1;
                        end else begin
                            if (((s + b) & 8'hFF) != 8'h00) cks_bad = cks_bad + 1;
                            case (fop)
                                8'h83: begin ack_nonce = {pay[3],pay[2],pay[1],pay[0]};
                                       saw_ack = saw_ack + 1; end
                                8'h81: begin hit_nonce  = {pay[3],pay[2],pay[1],pay[0]};
                                       hit_hash = {pay[4],pay[5],pay[6],pay[7],pay[8],pay[9],
                                                   pay[10],pay[11],pay[12],pay[13],pay[14],pay[15],
                                                   pay[16],pay[17],pay[18],pay[19],pay[20],pay[21],
                                                   pay[22],pay[23],pay[24],pay[25],pay[26],pay[27],
                                                   pay[28],pay[29],pay[30],pay[31],pay[32],pay[33],
                                                   pay[34],pay[35]};
                                       hit_scanned = {pay[36],pay[37],pay[38],pay[39]};
                                       saw_hit = saw_hit + 1;
                                       $display("t=%0t HIT#%0d nonce=%h scanned=%0d h0=%h h31=%h",
                                                $time, saw_hit, hit_nonce, hit_scanned,
                                                hit_hash[255:224], hit_hash[7:0]); end
                                8'h82: begin stat_status = pay[0]; nstat = nstat + 1; end
                            endcase
                            st = 0;
                        end
                    end
                end
            end
        end
    end

    // ------------------------------------------------------------- sequence
    task send_job(input [31:0] n0, input [255:0] tgt);
        integer j;
        begin
            pkt[0] = 8'hA5; pkt[1] = 8'h01;
            for (j = 0; j < 32; j = j + 1) pkt[2+j]  = MID [(255-8*j) -: 8];
            for (j = 0; j < 12; j = j + 1) pkt[34+j] = TAIL[(95-8*j) -: 8];
            pkt[46] = n0[7:0];   pkt[47] = n0[15:8];
            pkt[48] = n0[23:16]; pkt[49] = n0[31:24];
            for (j = 0; j < 32; j = j + 1) pkt[50+j] = tgt[(255-8*j) -: 8];
            send_frame(8'h01, 83);
        end
    endtask

    // poll (the monitor runs in its own process, so we cannot block on it)
    task wait_hits(input integer n, input integer max_ns);
        integer t;
        begin
            t = 0;
            while (saw_hit < n && t < max_ns) begin
                #(BITNS); t = t + BITNS;
            end
        end
    endtask

    reg [7:0] stat1;
    initial begin
        #800_000;                          // past the DUT's ~655 µs warm-up reset
        send_job(N0, TGT);

        // genesis nonce is ~300 nonces in; a few fast STATs stream meanwhile
        wait (saw_hit == 1);
        #(BITNS * 30);

        // STATREQ must return a STAT with hit-latched (bit1) set
        pkt[0] = 8'hA5; pkt[1] = 8'h04;
        send_frame(8'h04, 3);
        #50000;
        stat1 = stat_status;

        // ---- preemption regression: a target-1 job never hits, so the scan
        // is still busy when the second genesis JOB arrives.  Before the fix
        // that JOB was ACKed but silently dropped (no HIT, watchdog timeout).
        send_job(32'h4000_0000, 256'd1);
        wait (saw_ack == 2);
        #(BITNS * 40);                      // let the dead scan run a while
        send_job(N0, TGT);
        wait (saw_ack == 3);
        wait_hits(2, 1_000_000);            // ~300 nonces = 57 us; 1 ms is ample

        // ---- report
        $display("ack=%0d (nonce %h) hit=%0d (nonce %h scanned %0d) stat=%0d stat1=%b cks_bad=%0d parse_bad=%0d",
                 saw_ack, ack_nonce, saw_hit, hit_nonce, hit_scanned,
                 nstat, stat1, cks_bad, parse_bad);
        if (saw_ack != 3)              $display("FAIL: want 3 ACKs (genesis, dead, re-job)");
        else if (ack_nonce !== N0)     $display("FAIL: ACK echo %h != %h", ack_nonce, N0);
        else if (saw_hit != 2)         $display("FAIL: preemption - no HIT after the re-JOB");
        else if (hit_nonce !== HITN)   $display("FAIL: hit nonce %h != %h", hit_nonce, HITN);
        else if (hit_hash !== HASH)    $display("FAIL: hit hash mismatch");
        else if (hit_scanned > 1000)   $display("FAIL: preempted job restarted at %h but scanned=%0d", N0, hit_scanned);
        else if (nstat < 2)            $display("FAIL: want auto-STATs + STATREQ");
        else if ((stat1 & 8'h02) == 0) $display("FAIL: STATREQ status missing hit bit");
        else if (cks_bad != 0)         $display("FAIL: %0d bad checksums", cks_bad);
        else if (parse_bad != 0)       $display("FAIL: %0d unknown opcodes", parse_bad);
        else begin
            $display("PASS: protocol + genesis + preemption over UART");
            $finish;
        end
        $display("FAIL (see above)");
        $finish;
    end

    // global watchdog
    initial begin
        #30_000_000;
        $display("FAIL: timeout ack=%0d hit=%0d stat=%0d parse_bad=%0d cks_bad=%0d fstate=%b scan_busy=%b hit_latched=%b",
                 saw_ack, saw_hit, nstat, parse_bad, cks_bad,
                 dut.fstate, dut.scan_busy, dut.hit_latched);
        $finish;
    end
endmodule
