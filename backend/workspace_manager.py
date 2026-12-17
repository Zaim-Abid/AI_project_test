"""Workspace and project file management for Verilog Copilot IDE."""

from __future__ import annotations

import hashlib
import io
import os
import posixpath
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from backend.storage import (
    blob_delete_urls,
    blob_upload_file,
    cache_delete,
    cache_get,
    cache_set,
    ensure_pg_schema,
    get_pg_conn,
    has_postgres,
)

_DEFAULT_WS = Path(__file__).resolve().parent.parent / "verilog_workspace"
WORKSPACE_ROOT = (
    Path(tempfile.gettempdir()) / "verilog_workspace"
    if os.getenv("VERCEL")
    else _DEFAULT_WS
)

STARTER_TEMPLATES: dict[str, dict[str, str]] = {
    "counter_4bit": {
        "rtl/counter.v": """// 4-bit Synchronous Up-Counter with Active-High Reset & Enable
module counter #(
    parameter WIDTH = 4
) (
    input  wire             clk,
    input  wire             rst,
    input  wire             en,
    output reg  [WIDTH-1:0] count,
    output wire             overflow
);
    assign overflow = (count == 4'hF) & en;

    always @(posedge clk) begin
        if (rst) begin
            count <= 4'd0;
        end else if (en) begin
            count <= count + 4'd1;
        end
    end
endmodule
""",
        "tb/counter_tb.v": """// Testbench for 4-bit Synchronous Up-Counter
module counter_tb;
    reg        clk;
    reg        rst;
    reg        en;
    wire [3:0] count;
    wire       overflow;

    counter uut (
        .clk(clk),
        .rst(rst),
        .en(en),
        .count(count),
        .overflow(overflow)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        $dumpfile("counter.vcd");
        $dumpvars(0, counter_tb);

        rst = 1; en = 0;
        #12;
        rst = 0; en = 1;
        #170;
        en = 0;
        #20;
        $display("Final count = %d, overflow = %b", count, overflow);
        $finish;
    end

    always @(posedge clk) begin
        $display("t=%0t | rst=%b en=%b | count=%d (0x%h) | ovf=%b", $time, rst, en, count, count, overflow);
    end
endmodule
""",
    },
    "alu_4bit": {
        "rtl/alu.v": """// 4-bit Combinational ALU
module alu (
    input  wire [3:0] a,
    input  wire [3:0] b,
    input  wire [2:0] op,
    output reg  [3:0] result,
    output wire       zero
);
    assign zero = (result == 4'd0);

    always @(*) begin
        case (op)
            3'b000: result = a + b;      // ADD
            3'b001: result = a - b;      // SUB
            3'b010: result = a & b;      // AND
            3'b011: result = a | b;      // OR
            3'b100: result = a ^ b;      // XOR
            3'b101: result = ~a;         // NOT A
            3'b110: result = a << 1;     // SHL
            3'b111: result = a >> 1;     // SHR
            default: result = 4'd0;
        endcase
    end
endmodule
""",
        "tb/alu_tb.v": """// Testbench for 4-bit ALU
module alu_tb;
    reg  [3:0] a;
    reg  [3:0] b;
    reg  [2:0] op;
    wire [3:0] result;
    wire       zero;

    alu uut (
        .a(a),
        .b(b),
        .op(op),
        .result(result),
        .zero(zero)
    );

    initial begin
        a = 4'd6; b = 4'd3;
        op = 3'b000; #10; $display("ADD: %d + %d = %d (zero=%b)", a, b, result, zero);
        op = 3'b001; #10; $display("SUB: %d - %d = %d (zero=%b)", a, b, result, zero);
        op = 3'b010; #10; $display("AND: %b & %b = %b", a, b, result);
        op = 3'b011; #10; $display("OR:  %b | %b = %b", a, b, result);
        op = 3'b100; #10; $display("XOR: %b ^ %b = %b", a, b, result);
        op = 3'b101; #10; $display("NOT: ~%b = %b", a, result);
        a = 4'd5; b = 4'd5; op = 3'b001; #10;
        $display("ZERO TEST: %d - %d = %d (zero=%b)", a, b, result, zero);
        $finish;
    end
endmodule
""",
    },
    "shift_register": {
        "rtl/shift_reg.v": """// 4-bit Serial-In Parallel-Out (SIPO) Shift Register
module shift_reg (
    input  wire       clk,
    input  wire       rst,
    input  wire       en,
    input  wire       din,
    output reg  [3:0] q
);
    always @(posedge clk) begin
        if (rst) begin
            q <= 4'b0000;
        end else if (en) begin
            q <= {q[2:0], din};
        end
    end
endmodule
""",
        "tb/shift_reg_tb.v": """// Testbench for 4-bit Shift Register
module shift_reg_tb;
    reg        clk;
    reg        rst;
    reg        en;
    reg        din;
    wire [3:0] q;

    shift_reg uut (
        .clk(clk),
        .rst(rst),
        .en(en),
        .din(din),
        .q(q)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        rst = 1; en = 0; din = 0;
        #12;
        rst = 0; en = 1;
        din = 1; #10;
        din = 0; #10;
        din = 1; #10;
        din = 1; #10;
        en = 0; #20;
        $display("Shift Register Q = %b", q);
        $finish;
    end
endmodule
""",
    },
    "traffic_fsm": {
        "rtl/traffic_fsm.v": """// 2-Way Traffic Light Controller FSM
module traffic_fsm (
    input  wire       clk,
    input  wire       rst,
    output reg  [1:0] ns_light, // 00=RED, 01=YELLOW, 10=GREEN
    output reg  [1:0] ew_light
);
    localparam S_NS_GREEN  = 2'd0;
    localparam S_NS_YELLOW = 2'd1;
    localparam S_EW_GREEN  = 2'd2;
    localparam S_EW_YELLOW = 2'd3;

    reg [1:0] state;
    reg [2:0] timer;

    always @(posedge clk) begin
        if (rst) begin
            state <= S_NS_GREEN;
            timer <= 3'd0;
        end else begin
            timer <= timer + 3'd1;
            case (state)
                S_NS_GREEN:  if (timer == 3'd3) begin state <= S_NS_YELLOW; timer <= 3'd0; end
                S_NS_YELLOW: if (timer == 3'd1) begin state <= S_EW_GREEN;  timer <= 3'd0; end
                S_EW_GREEN:  if (timer == 3'd3) begin state <= S_EW_YELLOW; timer <= 3'd0; end
                S_EW_YELLOW: if (timer == 3'd1) begin state <= S_NS_GREEN;  timer <= 3'd0; end
                default: state <= S_NS_GREEN;
            endcase
        end
    end

    always @(*) begin
        case (state)
            S_NS_GREEN:  begin ns_light = 2'b10; ew_light = 2'b00; end
            S_NS_YELLOW: begin ns_light = 2'b01; ew_light = 2'b00; end
            S_EW_GREEN:  begin ns_light = 2'b00; ew_light = 2'b10; end
            S_EW_YELLOW: begin ns_light = 2'b00; ew_light = 2'b01; end
            default:     begin ns_light = 2'b00; ew_light = 2'b00; end
        endcase
    end
endmodule
""",
        "tb/traffic_fsm_tb.v": """// Testbench for Traffic Light Controller FSM
module traffic_fsm_tb;
    reg        clk;
    reg        rst;
    wire [1:0] ns_light;
    wire [1:0] ew_light;

    traffic_fsm uut (
        .clk(clk),
        .rst(rst),
        .ns_light(ns_light),
        .ew_light(ew_light)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        rst = 1;
        #12;
        rst = 0;
        #150;
        $display("FSM simulation complete");
        $finish;
    end

    always @(posedge clk) begin
        $display("t=%0t | NS=%b EW=%b", $time, ns_light, ew_light);
    end
endmodule
""",
    },
    "fifo_sync": {
        "rtl/fifo_sync.v": """// 4-Entry Synchronous FIFO (4-bit data)
module fifo_sync (
    input  wire       clk,
    input  wire       rst,
    input  wire       wr_en,
    input  wire       rd_en,
    input  wire [3:0] din,
    output reg  [3:0] dout,
    output wire       full,
    output wire       empty
);
    reg [3:0] mem0, mem1, mem2, mem3;
    reg [1:0] wptr, rptr;
    reg [2:0] count;

    assign full  = (count == 3'd4);
    assign empty = (count == 3'd0);

    always @(posedge clk) begin
        if (rst) begin
            wptr  <= 2'd0;
            rptr  <= 2'd0;
            count <= 3'd0;
            dout  <= 4'd0;
        end else begin
            if (wr_en && !full) begin
                case (wptr)
                    2'd0: mem0 <= din;
                    2'd1: mem1 <= din;
                    2'd2: mem2 <= din;
                    2'd3: mem3 <= din;
                endcase
                wptr <= wptr + 2'd1;
            end
            if (rd_en && !empty) begin
                case (rptr)
                    2'd0: dout <= mem0;
                    2'd1: dout <= mem1;
                    2'd2: dout <= mem2;
                    2'd3: dout <= mem3;
                endcase
                rptr <= rptr + 2'd1;
            end
            if ((wr_en && !full) && !(rd_en && !empty))
                count <= count + 3'd1;
            else if (!(wr_en && !full) && (rd_en && !empty))
                count <= count - 3'd1;
        end
    end
endmodule
""",
        "tb/fifo_sync_tb.v": """// Testbench for 4-Entry Synchronous FIFO
module fifo_sync_tb;
    reg        clk, rst, wr_en, rd_en;
    reg  [3:0] din;
    wire [3:0] dout;
    wire       full, empty;

    fifo_sync uut (
        .clk(clk), .rst(rst), .wr_en(wr_en), .rd_en(rd_en),
        .din(din), .dout(dout), .full(full), .empty(empty)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        rst = 1; wr_en = 0; rd_en = 0; din = 0;
        #12;
        rst = 0;
        wr_en = 1; din = 4'hA; #10;
        din = 4'hB; #10;
        din = 4'hC; #10;
        din = 4'hD; #10;
        wr_en = 0;
        $display("After 4 writes: full=%b empty=%b", full, empty);
        rd_en = 1; #40;
        rd_en = 0;
        $display("After 4 reads: full=%b empty=%b last_dout=0x%h", full, empty, dout);
        $finish;
    end
endmodule
""",
    },
    "uart_tx": {
        "rtl/uart_tx.v": """// Simple 8N1 UART Transmitter
module uart_tx (
    input  wire       clk,
    input  wire       rst,
    input  wire       tx_start,
    input  wire [7:0] tx_data,
    output reg        tx,
    output reg        busy
);
    reg [3:0] bit_idx;
    reg [7:0] shift_reg;

    always @(posedge clk) begin
        if (rst) begin
            tx        <= 1'b1;
            busy      <= 1'b0;
            bit_idx   <= 4'd0;
            shift_reg <= 8'd0;
        end else if (!busy) begin
            tx <= 1'b1;
            if (tx_start) begin
                busy      <= 1'b1;
                shift_reg <= tx_data;
                bit_idx   <= 4'd0;
                tx        <= 1'b0; // Start bit
            end
        end else begin
            if (bit_idx < 4'd8) begin
                tx        <= shift_reg[0];
                shift_reg <= {1'b0, shift_reg[7:1]};
                bit_idx   <= bit_idx + 4'd1;
            end else begin
                tx   <= 1'b1; // Stop bit
                busy <= 1'b0;
            end
        end
    end
endmodule
""",
        "tb/uart_tx_tb.v": """// Testbench for UART Transmitter
module uart_tx_tb;
    reg        clk, rst, tx_start;
    reg  [7:0] tx_data;
    wire       tx, busy;

    uart_tx uut (
        .clk(clk), .rst(rst), .tx_start(tx_start),
        .tx_data(tx_data), .tx(tx), .busy(busy)
    );

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        rst = 1; tx_start = 0; tx_data = 8'h55;
        #12;
        rst = 0;
        tx_start = 1; #10;
        tx_start = 0;
        #120;
        $display("UART TX finished, busy=%b tx=%b", busy, tx);
        $finish;
    end
endmodule
""",
    },
    "full_adder": {
        "rtl/adder_4bit.v": """// 4-bit Ripple-Carry Adder
module adder_4bit (
    input  wire [3:0] a,
    input  wire [3:0] b,
    input  wire       cin,
    output wire [3:0] sum,
    output wire       cout
);
    assign {cout, sum} = a + b + cin;
endmodule
""",
        "tb/adder_4bit_tb.v": """// Testbench for 4-bit Adder
module adder_4bit_tb;
    reg  [3:0] a, b;
    reg        cin;
    wire [3:0] sum;
    wire       cout;

    adder_4bit uut (.a(a), .b(b), .cin(cin), .sum(sum), .cout(cout));

    initial begin
        a = 4'd3; b = 4'd5; cin = 0; #10;
        $display("%d + %d + %b = %d (cout=%b)", a, b, cin, sum, cout);
        a = 4'd12; b = 4'd7; cin = 1; #10;
        $display("%d + %d + %b = %d (cout=%b)", a, b, cin, sum, cout);
        $finish;
    end
endmodule
""",
    },
    "mux_4to1": {
        "rtl/mux_4to1.v": """// 4-to-1 Multiplexer (4-bit wide)
module mux_4to1 (
    input  wire [3:0] d0,
    input  wire [3:0] d1,
    input  wire [3:0] d2,
    input  wire [3:0] d3,
    input  wire [1:0] sel,
    output reg  [3:0] y
);
    always @(*) begin
        case (sel)
            2'b00: y = d0;
            2'b01: y = d1;
            2'b10: y = d2;
            2'b11: y = d3;
            default: y = 4'd0;
        endcase
    end
endmodule
""",
        "tb/mux_4to1_tb.v": """// Testbench for 4-to-1 Multiplexer
module mux_4to1_tb;
    reg  [3:0] d0, d1, d2, d3;
    reg  [1:0] sel;
    wire [3:0] y;

    mux_4to1 uut (.d0(d0), .d1(d1), .d2(d2), .d3(d3), .sel(sel), .y(y));

    initial begin
        d0 = 4'h1; d1 = 4'h4; d2 = 4'h9; d3 = 4'hF;
        sel = 2'b00; #10; $display("sel=%b -> y=0x%h", sel, y);
        sel = 2'b01; #10; $display("sel=%b -> y=0x%h", sel, y);
        sel = 2'b10; #10; $display("sel=%b -> y=0x%h", sel, y);
        sel = 2'b11; #10; $display("sel=%b -> y=0x%h", sel, y);
        $finish;
    end
endmodule
""",
    },
    "d_ff": {
        "rtl/d_ff.v": """// D Flip-Flop with Synchronous Reset and Enable
module d_ff (
    input  wire clk,
    input  wire rst,
    input  wire en,
    input  wire d,
    output reg  q
);
    always @(posedge clk) begin
        if (rst) q <= 1'b0;
        else if (en) q <= d;
    end
endmodule
""",
        "tb/d_ff_tb.v": """// Testbench for D Flip-Flop
module d_ff_tb;
    reg  clk, rst, en, d;
    wire q;

    d_ff uut (.clk(clk), .rst(rst), .en(en), .d(d), .q(q));

    initial clk = 0;
    always #5 clk = ~clk;

    initial begin
        rst = 1; en = 0; d = 0; #12;
        rst = 0; en = 1; d = 1; #10;
        d = 0; #10;
        en = 0; d = 1; #20;
        $display("Final q=%b", q);
        $finish;
    end
endmodule
""",
    },
}


class WorkspaceManager:
    """Manages Verilog project files per user account (Neon Postgres + Vercel Blob + Redis)
    with local filesystem fallback when no user or database is configured.
    """

    def __init__(self, root: Path | None = None, user_email: str | None = None) -> None:
        self.user_email = user_email.strip().lower() if user_email else None
        self.use_cloud = bool(self.user_email and has_postgres())
        if self.use_cloud:
            ensure_pg_schema()
        else:
            base = (root or WORKSPACE_ROOT).resolve()
            if self.user_email:
                ehash = hashlib.sha256(self.user_email.encode("utf-8")).hexdigest()[:16]
                self.root = (base / "users" / ehash).resolve()
                self.root.mkdir(parents=True, exist_ok=True)
            else:
                self.root = base
                self.root.mkdir(parents=True, exist_ok=True)
                if not any(self.root.iterdir()):
                    self.load_template("counter_4bit")

    @staticmethod
    def _clean_rel(rel_path: str) -> str:
        cleaned = posixpath.normpath(rel_path.strip().lstrip("/\\").replace("\\", "/"))
        if not cleaned or cleaned in (".", "..") or cleaned.startswith("../"):
            raise ValueError(f"Invalid path: {rel_path}")
        return cleaned

    def _ws_cache_key(self) -> str:
        return f"vp:ws:{self.user_email}"

    def _cloud_get_map(self) -> dict[str, str]:
        cached = cache_get(self._ws_cache_key())
        if isinstance(cached, dict):
            return cached
        files: dict[str, str] = {}
        with get_pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT path, content FROM user_files WHERE user_email = %s ORDER BY path",
                    (self.user_email,),
                )
                for path, content in cur.fetchall():
                    files[path] = content
        cache_set(self._ws_cache_key(), files, ttl_seconds=300)
        return files

    def _ensure_cloud_seeded(self) -> None:
        files = self._cloud_get_map()
        if not files:
            self.load_template("counter_4bit")

    def _safe_path(self, rel_path: str) -> Path:
        cleaned = self._clean_rel(rel_path)
        target = (self.root / cleaned).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError(f"Access denied outside workspace: {rel_path}")
        return target

    def list_tree(self) -> list[dict[str, Any]]:
        """Return a flat + hierarchical representation of files and folders."""
        if self.use_cloud:
            files = self._cloud_get_map()
            dirs: set[str] = set()
            items: list[dict[str, Any]] = []
            for path in files:
                parts = path.split("/")
                for i in range(1, len(parts)):
                    dirs.add("/".join(parts[:i]))
            for d in sorted(dirs, key=str.lower):
                items.append({"path": d, "name": d.split("/")[-1], "type": "dir", "size": 0})
            for path in sorted(files.keys(), key=str.lower):
                if path.endswith("/.keep"):
                    continue
                items.append({
                    "path": path,
                    "name": path.split("/")[-1],
                    "type": "file",
                    "size": len(files[path].encode("utf-8")),
                })
            return items

        items = []
        for path in sorted(self.root.rglob("*"), key=lambda p: (not p.is_dir(), p.as_posix().lower())):
            rel = path.relative_to(self.root).as_posix()
            items.append({
                "path": rel,
                "name": path.name,
                "type": "dir" if path.is_dir() else "file",
                "size": path.stat().st_size if path.is_file() else 0,
            })
        return items

    def list_files(self) -> list[str]:
        if self.use_cloud:
            return [p for p in sorted(self._cloud_get_map().keys()) if not p.endswith("/.keep")]
        return [
            p.relative_to(self.root).as_posix()
            for p in sorted(self.root.rglob("*"))
            if p.is_file()
        ]

    def read_file(self, rel_path: str) -> str:
        if self.use_cloud:
            cleaned = self._clean_rel(rel_path)
            files = self._cloud_get_map()
            if cleaned not in files:
                raise FileNotFoundError(f"File not found: {rel_path}")
            return files[cleaned]
        target = self._safe_path(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {rel_path}")
        return target.read_text(encoding="utf-8")

    def write_file(self, rel_path: str, content: str) -> str:
        if self.use_cloud:
            cleaned = self._clean_rel(rel_path)
            blob_url = blob_upload_file(self.user_email, cleaned, content) if not cleaned.endswith("/.keep") else ""
            now = int(time.time())
            size = len(content.encode("utf-8"))
            with get_pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO user_files (user_email, path, content, blob_url, size, updated_at)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (user_email, path) DO UPDATE
                        SET content = EXCLUDED.content,
                            blob_url = CASE WHEN EXCLUDED.blob_url <> '' THEN EXCLUDED.blob_url ELSE user_files.blob_url END,
                            size = EXCLUDED.size,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (self.user_email, cleaned, content, blob_url, size, now),
                    )
                conn.commit()
            cache_delete(self._ws_cache_key())
            return cleaned

        target = self._safe_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target.relative_to(self.root).as_posix()

    def create_folder(self, rel_path: str) -> str:
        if self.use_cloud:
            cleaned = self._clean_rel(rel_path)
            self.write_file(f"{cleaned}/.keep", "")
            return cleaned
        target = self._safe_path(rel_path)
        target.mkdir(parents=True, exist_ok=True)
        return target.relative_to(self.root).as_posix()

    def rename_path(self, old_path: str, new_path: str) -> str:
        if self.use_cloud:
            old_c = self._clean_rel(old_path)
            new_c = self._clean_rel(new_path)
            content = self.read_file(old_c)
            self.write_file(new_c, content)
            self.delete_path(old_c)
            return new_c

        src = self._safe_path(old_path)
        dst = self._safe_path(new_path)
        if not src.exists():
            raise FileNotFoundError(f"Path not found: {old_path}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        return dst.relative_to(self.root).as_posix()

    def duplicate_path(self, src_path: str) -> str:
        if self.use_cloud:
            cleaned = self._clean_rel(src_path)
            content = self.read_file(cleaned)
            p = Path(cleaned)
            files = self._cloud_get_map()
            idx = 1
            while True:
                cand = (p.parent / f"{p.stem}_copy{idx}{p.suffix}").as_posix().lstrip("./")
                if cand not in files:
                    return self.write_file(cand, content)
                idx += 1

        src = self._safe_path(src_path)
        if not src.is_file():
            raise FileNotFoundError(f"File not found: {src_path}")
        stem = src.stem
        suffix = src.suffix
        idx = 1
        while True:
            cand = src.with_name(f"{stem}_copy{idx}{suffix}")
            if not cand.exists():
                shutil.copy2(src, cand)
                return cand.relative_to(self.root).as_posix()
            idx += 1

    def delete_path(self, rel_path: str) -> None:
        if self.use_cloud:
            cleaned = self._clean_rel(rel_path)
            with get_pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT path, blob_url FROM user_files WHERE user_email = %s AND (path = %s OR path LIKE %s)",
                        (self.user_email, cleaned, f"{cleaned}/%"),
                    )
                    rows = cur.fetchall()
                    if not rows:
                        raise FileNotFoundError(f"Path not found: {rel_path}")
                    urls = [r[1] for r in rows if r[1]]
                    cur.execute(
                        "DELETE FROM user_files WHERE user_email = %s AND (path = %s OR path LIKE %s)",
                        (self.user_email, cleaned, f"{cleaned}/%"),
                    )
                conn.commit()
            blob_delete_urls(urls)
            cache_delete(self._ws_cache_key())
            return

        target = self._safe_path(rel_path)
        if not target.exists():
            raise FileNotFoundError(f"Path not found: {rel_path}")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

    def export_zip_bytes(self) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            if self.use_cloud:
                for path, content in sorted(self._cloud_get_map().items()):
                    if not path.endswith("/.keep"):
                        zf.writestr(path, content)
            else:
                for p in sorted(self.root.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(self.root).as_posix())
        return buf.getvalue()

    def clear_workspace(self) -> None:
        if self.use_cloud:
            with get_pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT blob_url FROM user_files WHERE user_email = %s", (self.user_email,))
                    urls = [r[0] for r in cur.fetchall() if r[0]]
                    cur.execute("DELETE FROM user_files WHERE user_email = %s", (self.user_email,))
                conn.commit()
            blob_delete_urls(urls)
            cache_delete(self._ws_cache_key())
            return

        for child in list(self.root.iterdir()):
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()

    def load_template(self, template_name: str) -> list[str]:
        if template_name not in STARTER_TEMPLATES:
            raise ValueError(f"Unknown template: {template_name}")
        self.clear_workspace()
        created: list[str] = []
        for rel_path, content in STARTER_TEMPLATES[template_name].items():
            created.append(self.write_file(rel_path, content))
        return created
