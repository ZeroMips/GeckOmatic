//
// Copyright (c) 2026 Dirk Eibach
// SPDX-License-Identifier: BSD-2-Clause
//
// Test bench for the patched usb_hid_host core (gateware/usb_hid_rtl.py) with a behavioural low-speed USB keyboard (iverilog, tests/test_usb_hid.py).
//
// The model attaches (1.5k pull-up on D-), receives packets with its own bit clock (BIT_PPM off the nominal 1.5 Mbit/s, resynchronized on every
// transition), decodes NRZI and bit stuffing, checks the PID check bits, CRC5 of tokens and CRC16 of data packets, and answers like a device:
// ACK to SETUP data, descriptors in 8 byte DATA0/DATA1 packets on IN(ep0), zero length status packets, SET_ADDRESS takes effect after its status
// stage, a bus reset (SE0 longer than 10 us) returns to address 0. On IN(ep1) it sends the next queued 8 byte report, or NAK if there is none.
//
// Sequence: attach, wait for the core to report a keyboard (typ 1), then send the reports of the table below one by one; each must arrive as a
// `report` pulse with report_len 8 and the same 8 bytes. Packets the core receives that are not 8 bytes long are counted (`short reports`).
// Prints "PASS" at the end, "FAIL: ..." and $fatal on any error.

`timescale 1ns/1ps

module usb_kbd_tb;
    parameter INTERVAL = 1199;          // core's frame: 0.1 ms instead of 1 ms (simulation speed)
    parameter real BIT_PPM = 3000.0;    // device bit clock offset (USB allows 1.5 % for low speed devices)
    parameter integer NREP = 6;
    parameter real TURNAROUND = 3.0;    // device response delay in bit times after the host's EOP (USB: 2 to 7.5)

    real TCLK = 1000.0 / 12.0;          // 12 MHz
    real TB   = 1000.0 / 1.5 * (1.0 + BIT_PPM * 1e-6);

    // ---------------------------------------------------------------- core
    reg clk = 0, rst_n = 0;
    always #(TCLK / 2) clk = ~clk;

    wire dp, dm;
    wire dp_o, dm_o, oe;
    wire [1:0] typ;
    wire report, conerr;
    wire [3:0] report_len;
    wire [63:0] hid_report;
    wire [7:0] key_modifiers, key1, key2, key3, key4, mouse_btn, mouse_dx, mouse_dy;

`ifdef PORT
    // the whole port of gateware/usb_hid.py (tests/test_usb_hid.py build_port): key events in the sys domain (50 MHz)
    reg sys_clk = 0;
    always #10 sys_clk = ~sys_clk;
    wire ev_valid, kbd;
    wire [31:0] ev_data;
    reg ev_pop = 0;
    usb_hid_port port(
        .sys_clk(sys_clk), .sys_rst(~rst_n), .usb_clk(clk), .usb_rst(~rst_n),
        .dp_i(dp), .dm_i(dm), .dp_o(dp_o), .dm_o(dm_o), .oe(oe),
        .ev_valid(ev_valid), .ev_data(ev_data), .ev_pop(ev_pop), .kbd(kbd));
    assign typ = kbd ? 2'd1 : 2'd0;
    assign conerr = 1'b0;
`else
    usb_hid_host #(.INTERVAL(INTERVAL)) dut(
        .usbclk(clk), .usbrst_n(rst_n),
        .usb_dm_i(dm), .usb_dp_i(dp), .usb_dm_o(dm_o), .usb_dp_o(dp_o), .usb_oe(oe), .report_len(report_len),
        .typ(typ), .report(report), .conerr(conerr),
        .key_modifiers(key_modifiers), .key1(key1), .key2(key2), .key3(key3), .key4(key4),
        .mouse_btn(mouse_btn), .mouse_dx(mouse_dx), .mouse_dy(mouse_dy),
        .game_l(), .game_r(), .game_u(), .game_d(), .game_a(), .game_b(), .game_x(), .game_y(), .game_sel(), .game_sta(),
        .dbg_hid_report(hid_report));
`endif

    // ---------------------------------------------------------------- bus: host 15k pull-downs, device 1.5k pull-up on D- (low speed)
    reg attached = 0;
    reg dev_oe = 0, dev_dp = 0, dev_dm = 0;
    assign dp = oe ? dp_o : 1'bz;
    assign dm = oe ? dm_o : 1'bz;
    assign dp = dev_oe ? dev_dp : 1'bz;
    assign dm = dev_oe ? dev_dm : 1'bz;
    assign (weak0, highz1) dp = 1'b0;
    assign (weak0, highz1) dm = 1'b0;
    assign (pull1, highz0) dm = attached ? 1'b1 : 1'b0;

    localparam [1:0] SE0 = 2'b00, J = 2'b01, K = 2'b10, SE1 = 2'b11;   // {dp, dm}
    wire [1:0] line = {dp, dm};

    integer errors = 0;
    task fail(input [8*80-1:0] msg); begin
        $display("FAIL: %0s (t=%0t)", msg, $time); errors = errors + 1; $fatal(1);
    end endtask

    // ---------------------------------------------------------------- CRC
    function [4:0] crc5(input [10:0] d);
        integer i; reg [4:0] c; begin
            c = 5'h1f;
            for (i = 0; i < 11; i = i + 1)
                c = (c[0] ^ d[i]) ? ((c >> 1) ^ 5'h14) : (c >> 1);
            crc5 = ~c;
        end
    endfunction

    reg [7:0] buf_[0:63];       // last received packet (without SYNC)
    integer   nbuf;
    reg [7:0] txb[0:15];

    function [15:0] crc16(input integer first, input integer n, input integer tx);
        integer i, b; reg [15:0] c; reg [7:0] v; begin
            c = 16'hffff;
            for (i = first; i < first + n; i = i + 1) begin
                v = tx ? txb[i] : buf_[i];
                for (b = 0; b < 8; b = b + 1)
                    c = (c[0] ^ v[b]) ? ((c >> 1) ^ 16'ha001) : (c >> 1);
            end
            crc16 = ~c;
        end
    endfunction

    // ---------------------------------------------------------------- receive
    // Waits for a packet. result: 0 packet in buf_/nbuf, 1 bus reset, 2 timeout (no packet start within `timeout` ns; keep-alive EOPs do not count).
    task rx_packet(input real timeout, output integer result);
        real t0, tedge, tnext, tse0;
        reg [1:0] prev, s;
        integer ones, nbits, done;
        reg [7:0] sh;
        begin
            t0 = $realtime; result = -1;
            while (result < 0) begin
                if (line == K) result = 0;
                else if (line == SE0) begin
                    tse0 = $realtime;
                    while (line == SE0) #(TB / 16);
                    if ($realtime - tse0 > 10000.0) result = 1;     // bus reset
                end else if ($realtime - t0 > timeout) result = 2;
                else #(TB / 16);
            end
            if (result == 0) begin
                tedge = $realtime; tnext = tedge + TB / 2;
                prev = J; s = K; ones = 0; nbits = 0; nbuf = 0; done = 0; sh = 0;
                while (!done) begin
                    #(TB / 16);
                    if (line != SE0 && line != s) begin s = line; tedge = $realtime; tnext = tedge + TB / 2; end
                    if ($realtime >= tnext) begin
                        tnext = tnext + TB;
                        if (line == SE0) done = 1;
                        else if (line == SE1) fail("SE1 on the bus");
                        else if (ones == 6) begin
                            if (line == prev) fail("bit stuffing error");
                            ones = 0; prev = line;
                        end else begin
                            sh = {(line == prev), sh[7:1]};
                            ones = (line == prev) ? ones + 1 : 0;
                            prev = line;
                            nbits = nbits + 1;
                            if (nbits % 8 == 0) begin
                                if (nbits == 8) begin
                                    if (sh != 8'h80) fail("bad SYNC");
                                end else begin buf_[nbuf] = sh; nbuf = nbuf + 1; end
                            end
                        end
                    end
                end
                if (nbits % 8 != 0) fail("packet not a multiple of 8 bits");
                while (line != J) #(TB / 16);
                if (nbuf < 1 || buf_[0][3:0] != ~buf_[0][7:4]) fail("bad PID check bits");
            end
        end
    endtask

    // ---------------------------------------------------------------- transmit txb[0..n-1] (PID first; SYNC and EOP added)
    task tx_packet(input integer n);
        integer i, b, ones; reg [7:0] v; reg [1:0] lvl;
        begin
            #(TURNAROUND * TB);        // turnaround, from the SE0-to-J transition of the host's EOP (rx_packet returns there)
            dev_oe = 1; lvl = J; ones = 0;
            for (i = -1; i < n; i = i + 1) begin
                v = (i < 0) ? 8'h80 : txb[i];
                for (b = 0; b < 8; b = b + 1) begin
                    if (v[b]) ones = ones + 1;
                    else begin lvl = ~lvl; ones = 0; end
                    {dev_dp, dev_dm} = lvl; #(TB);
                    if (ones == 6) begin lvl = ~lvl; ones = 0; {dev_dp, dev_dm} = lvl; #(TB); end
                end
            end
            {dev_dp, dev_dm} = SE0; #(2 * TB);
            {dev_dp, dev_dm} = J;   #(TB);
            dev_oe = 0;
        end
    endtask

    task tx_handshake(input [7:0] pid); begin txb[0] = pid; tx_packet(1); end endtask

    task tx_data(input [7:0] pid, input integer n);   // payload in txb[1..n]
        reg [15:0] c; begin
            txb[0] = pid;
            c = crc16(1, n, 1);
            txb[n + 1] = c[7:0]; txb[n + 2] = c[15:8];
            tx_packet(n + 3);
        end
    endtask

    // ---------------------------------------------------------------- descriptors
    reg [7:0] dev_desc[0:17];
    reg [7:0] cfg_desc[0:33];
    initial begin : descriptors
        integer i;
        reg [8*18-1:0] d;
        reg [8*34-1:0] c;
        //      len  type bcdUSB    cls  sub  prot mps  idVendor  idProduct bcdDev    iMf  iPr  iSn  ncfg
        d = {8'd18, 8'd1, 16'h1001, 8'd0, 8'd0, 8'd0, 8'd8, 16'h6b04, 16'h1100, 16'h0001, 8'd0, 8'd0, 8'd0, 8'd1};
        for (i = 0; i < 18; i = i + 1) dev_desc[i] = d[8*(17-i) +: 8];
        c = {8'd9, 8'd2, 16'h2200, 8'd1, 8'd1, 8'd0, 8'ha0, 8'd50,            // configuration, wTotalLength 34 (little endian)
             8'd9, 8'd4, 8'd0, 8'd0, 8'd1, 8'd3, 8'd1, 8'd1, 8'd0,           // interface: HID, boot, keyboard
             8'd9, 8'h21, 16'h1101, 8'd0, 8'd1, 8'h22, 16'h3f00,             // HID
             8'd7, 8'd5, 8'h81, 8'd3, 16'h0800, 8'd10};                       // endpoint 1 IN, interrupt, 8 bytes, 10 ms
        for (i = 0; i < 34; i = i + 1) cfg_desc[i] = c[8*(33-i) +: 8];
    end

    // ---------------------------------------------------------------- device
    reg [6:0] addr = 0, new_addr = 0;
    reg       addr_pending = 0;
    reg       configured = 0;
    integer   in_len = 0, in_off = 0, in_src = 0;     // ep0 IN data: source 1 device, 2 config descriptor
    reg       ep0_tog = 1, ep1_tog = 0, in_status = 0;
    reg [63:0] repq[0:15];
    integer   rep_wr = 0, rep_rd = 0;
    integer   n_setup = 0, n_in1 = 0, n_nak = 0, n_reset = 0;

    task handle_setup;
        integer r; reg [15:0] c, wlen; begin
            rx_packet(20 * TB, r);
            if (r != 0 || buf_[0] != 8'hc3 || nbuf != 11) fail("SETUP not followed by an 8 byte DATA0");
            c = crc16(1, 8, 0);
            if ({buf_[10], buf_[9]} != c) fail("CRC16 of SETUP data");
            tx_handshake(8'hd2);
            n_setup = n_setup + 1;
            wlen = {buf_[8], buf_[7]};
            ep0_tog = 1; in_off = 0; in_len = 0; in_src = 0; in_status = 1;
            case ({buf_[1], buf_[2]})
                16'h8006: begin
                    in_status = 0;
                    if (buf_[4] == 1) begin in_src = 1; in_len = (wlen < 18) ? wlen : 18; end
                    else if (buf_[4] == 2) begin in_src = 2; in_len = (wlen < 34) ? wlen : 34; end
                    else fail("unexpected GET_DESCRIPTOR type");
                    $display("  device: GET_DESCRIPTOR type %0d, wLength %0d", buf_[4], wlen);
                end
                16'h0005: begin new_addr = buf_[3]; addr_pending = 1; $display("  device: SET_ADDRESS %0d", buf_[3]); end
                16'h0009: begin configured = 1; $display("  device: SET_CONFIGURATION %0d", buf_[3]); end
                default:  $display("  device: request %02x %02x (status only)", buf_[1], buf_[2]);
            endcase
        end
    endtask

    task handle_in(input [3:0] ep);
        integer r, i, n; reg [63:0] rep; begin
            if (ep == 0) begin
                n = in_status ? 0 : ((in_len - in_off > 8) ? 8 : in_len - in_off);
                for (i = 0; i < n; i = i + 1) txb[1 + i] = (in_src == 1) ? dev_desc[in_off + i] : cfg_desc[in_off + i];
                tx_data(ep0_tog ? 8'h4b : 8'hc3, n);
                rx_packet(20 * TB, r);
                if (r == 0 && buf_[0] == 8'hd2) begin
                    in_off = in_off + n; ep0_tog = ~ep0_tog;
                    if (in_status && addr_pending) begin addr = new_addr; addr_pending = 0; end
                end else if (r == 0) fail("no ACK after DATA");
            end else if (ep == 1) begin
                n_in1 = n_in1 + 1;
                if (rep_rd == rep_wr) begin tx_handshake(8'h5a); n_nak = n_nak + 1; end
                else begin
                    rep = repq[rep_rd % 16];
                    for (i = 0; i < 8; i = i + 1) txb[1 + i] = rep[8*i +: 8];
                    tx_data(ep1_tog ? 8'h4b : 8'hc3, 8);
                    rx_packet(20 * TB, r);
                    if (r == 0 && buf_[0] == 8'hd2) begin rep_rd = rep_rd + 1; ep1_tog = ~ep1_tog; end
                end
            end else tx_handshake(8'h1e);   // STALL
        end
    endtask

    initial begin : device
        integer r; reg [10:0] tok;
        wait (attached);
        forever begin
            rx_packet(1.0e12, r);
            if (r == 1) begin
                addr = 0; addr_pending = 0; configured = 0; ep1_tog = 0; n_reset = n_reset + 1;
                $display("  device: bus reset (t=%0t)", $time);
            end else if (r == 0) begin
                if (buf_[0] == 8'h2d || buf_[0] == 8'h69 || buf_[0] == 8'he1) begin
                    if (nbuf != 3) fail("token is not 3 bytes");
                    tok = {buf_[2][2:0], buf_[1]};
                    if (buf_[2][7:3] != crc5(tok)) fail("CRC5 of token");
                    if (tok[6:0] == addr) begin
                        if (buf_[0] == 8'h2d) handle_setup;
                        else if (buf_[0] == 8'h69) handle_in(tok[10:7]);
                        else fail("OUT token not expected");
                    end
                end else if (buf_[0] != 8'hd2) begin
                    $display("FAIL: unexpected PID %02x", buf_[0]); $fatal(1);
                end
            end
        end
    end

    // ---------------------------------------------------------------- check the core's reports
    integer n_report = 0, n_short = 0;
    reg [63:0] last_report;
`ifdef PORT
    // collect the key events
    reg [31:0] evq[0:63];
    integer nev = 0;
    always @(posedge sys_clk) begin
        ev_pop <= 0;
        if (ev_valid && !ev_pop) begin evq[nev] <= ev_data; nev <= nev + 1; ev_pop <= 1; end
    end
    // expected events per report of the table: {valid, 13'b0, repeat, pressed, modifiers, usage}
    integer ev_count[0:5];
    reg [31:0] ev_exp[0:13];
    initial begin
        ev_count[0] = 1; ev_count[1] = 1; ev_count[2] = 1; ev_count[3] = 1; ev_count[4] = 4; ev_count[5] = 6;
        ev_exp[0]  = 32'h8001_0004;     // a down
        ev_exp[1]  = 32'h8000_0004;     // a up
        ev_exp[2]  = 32'h8001_0205;     // b down, left shift
        ev_exp[3]  = 32'h8001_0206;     // c down
        ev_exp[4]  = 32'h8001_1107;     // d e f g down, both ctrl
        ev_exp[5]  = 32'h8001_1108;
        ev_exp[6]  = 32'h8001_1109;
        ev_exp[7]  = 32'h8001_110a;
        ev_exp[8]  = 32'h8000_0005;     // all up
        ev_exp[9]  = 32'h8000_0006;
        ev_exp[10] = 32'h8000_0007;
        ev_exp[11] = 32'h8000_0008;
        ev_exp[12] = 32'h8000_0009;
        ev_exp[13] = 32'h8000_000a;
    end
`else
    always @(posedge clk) if (report) begin
        if (report_len == 8) begin n_report = n_report + 1; last_report = hid_report; end
        else n_short = n_short + 1;
    end
`endif

    reg [63:0] table_[0:NREP-1];
    initial begin
        // byte 0 modifiers, 1 reserved, 2-7 keys (the 64 bit value is little endian: byte 0 in bits 7:0)
        if (NREP > 0) table_[0] = 64'h0000_0000_0004_0000;    // 'a'
        if (NREP > 1) table_[1] = 64'h0000_0000_0000_0000;    // release
        if (NREP > 2) table_[2] = 64'h0000_0000_0005_0002;    // left shift + 'b'
        if (NREP > 3) table_[3] = 64'h0000_0000_0605_0002;    // + 'c'
        if (NREP > 4) table_[4] = 64'h0a09_0807_0605_0011;    // 6 keys, right ctrl + left ctrl (0x11): stuffing in the data
        if (NREP > 5) table_[5] = 64'h0000_0000_0000_0000;    // release
    end

    initial begin : main
        integer i, j, k; real t;
        if ($test$plusargs("vcd")) begin $dumpfile("usb_kbd_tb.vcd"); $dumpvars(0, usb_kbd_tb); end
        #(20 * TCLK) rst_n = 1;
        #(100000.0) attached = 1;
        t = $realtime;
        while (typ !== 2'd1 || !configured) begin
            #(10000.0);
            if ($realtime - t > 100.0e6) fail("no keyboard detected within 100 ms");
        end
        $display("keyboard detected after %0.1f ms, %0d setups, %0d bus resets, %0d short reports", ($realtime - t) / 1e6, n_setup, n_reset, n_short);
        if (addr != 1) fail("device not at address 1");
`ifdef PORT
        k = 0;
        for (i = 0; i < NREP; i = i + 1) begin
            repq[rep_wr % 16] = table_[i]; rep_wr = rep_wr + 1;
            k = k + ev_count[i];
            t = $realtime;
            while (nev < k) begin
                #(10000.0);
                if ($realtime - t > 20.0e6) fail("events not received within 20 ms");
            end
            #(100000.0);
            if (nev != k) fail("too many events");
            for (j = k - ev_count[i]; j < k; j = j + 1) begin
                if (evq[j] !== ev_exp[j]) begin $display("FAIL: event %0d: got %08x, expected %08x", j, evq[j], ev_exp[j]); $fatal(1); end
            end
            $display("report %0d ok: %0d events", i, ev_count[i]);
        end
        #(5.0e6);
        if (nev != k) fail("event without a report");
`else
        for (i = 0; i < NREP; i = i + 1) begin
            k = n_report;
            repq[rep_wr % 16] = table_[i]; rep_wr = rep_wr + 1;
            t = $realtime;
            while (n_report == k) begin
                #(10000.0);
                if ($realtime - t > 20.0e6) fail("report not received within 20 ms");
            end
            if (last_report != table_[i]) begin
                $display("FAIL: report %0d: got %016x, expected %016x", i, last_report, table_[i]); $fatal(1);
            end
            if (n_report != k + 1) fail("more than one report");
            $display("report %0d ok: %016x", i, last_report);
        end
        // nothing queued: the device NAKs, the core must not report
        k = n_report;
        #(5.0e6);
        if (n_report != k) fail("report without data");
`endif
        if (n_nak == 0) fail("no NAKed polls");
        if (conerr) fail("conerr set");
        $display("polls %0d, NAKs %0d, short reports %0d", n_in1, n_nak, n_short);
        $display("PASS");
        $finish;
    end
endmodule
