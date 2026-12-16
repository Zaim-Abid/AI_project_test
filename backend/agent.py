"""Codex-style Verilog AI Agent using Google Gemini (google-genai) with IDE tool calling."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Generator

from google import genai
from google.genai import types

from backend.verilog_engine import elaborate_project, simulate_project
from backend.workspace_manager import WorkspaceManager

SYSTEM_PROMPT = """You are **VerilogPilot**, an autonomous hardware engineering AI agent embedded inside a Verilog HDL Web IDE (similar to Codex).

Your job is to take the user's hardware design request and build a complete, working, well-structured Verilog-2001 project directly in the IDE workspace.

### Workflow
1. **Explore**: Check existing files with `list_files` if needed.
2. **Design & Organize**: Create clean folder structures (e.g. `rtl/` for synthesizable Verilog modules, `tb/` for self-checking testbenches, `README.md` if helpful).
3. **Write Synthesizable Verilog-2001**:
   - Use standard Verilog-2001 (`module ... endmodule`, `input wire`, `output reg`, `always @(posedge clk)`, `always @(*)`, `assign`, `parameter`).
   - Keep designs clean and modular. Avoid SystemVerilog-only keywords like `logic` or `always_ff` unless requested, so both the built-in simulator and Icarus Verilog work seamlessly.
4. **Write a Self-Checking Testbench**:
   - Always create a testbench in `tb/<name>_tb.v` unless the user asks not to.
   - Include `$dumpfile(...)`, `$dumpvars(...)`, `$display(...)` for key events/checks, and `$finish;`.
   - Use `always #5 clk = ~clk;` and `initial clk = 0;` for clocks.
5. **Verify & Self-Correct**:
   - Batch multiple `write_file` calls in the same turn when creating RTL and testbench files so you finish quickly.
   - ALWAYS call `run_simulation` on your testbench after writing the files.
   - If there are syntax errors or unexpected simulation outputs, fix the files and re-run `run_simulation`.
   - Also call `elaborate_design` on your top RTL module so the hardware diagram is updated.
6. **Summarize**: Explain concisely what files you created, how the hardware works, and the simulation results.
"""


def _read_all_verilog(ws: WorkspaceManager) -> dict[str, str]:
    files: dict[str, str] = {}
    for rel in ws.list_files():
        if rel.endswith((".v", ".sv")):
            files[rel] = ws.read_file(rel)
    return files


def run_agent_stream(
    prompt: str,
    ws: WorkspaceManager,
    api_key: str | None = None,
    model: str = "gemini-3.8-flash",
    history: list[dict[str, str]] | None = None,
    active_file: str | None = None,
    active_content: str | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Run the Verilog AI agent and yield structured SSE event dicts."""
    resolved_key = (api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not resolved_key:
        yield {
            "type": "error",
            "message": "No Gemini API key configured. Click the Key/Settings icon in the AI Agent panel to enter your GEMINI_API_KEY (or set it in .env).",
        }
        yield {"type": "done"}
        return

    client = genai.Client(api_key=resolved_key)

    # Define tool functions for Gemini
    def list_files() -> dict[str, Any]:
        """List all files in the Verilog IDE workspace."""
        return {"files": ws.list_files()}

    def read_file(path: str) -> dict[str, Any]:
        """Read the contents of a file in the workspace.
        Args:
            path: Relative path to the file (e.g. 'rtl/alu.v').
        """
        try:
            return {"path": path, "content": ws.read_file(path)}
        except Exception as exc:
            return {"error": str(exc)}

    def write_file(path: str, content: str) -> dict[str, Any]:
        """Create or overwrite a file in the workspace (creates parent folders automatically).
        Args:
            path: Relative path such as 'rtl/uart_tx.v' or 'tb/uart_tx_tb.v'.
            content: Full Verilog or text content of the file.
        """
        try:
            saved = ws.write_file(path, content)
            return {"status": "written", "path": saved, "bytes": len(content)}
        except Exception as exc:
            return {"error": str(exc)}

    def delete_file(path: str) -> dict[str, Any]:
        """Delete a file or folder from the workspace.
        Args:
            path: Relative path to delete.
        """
        try:
            ws.delete_path(path)
            return {"status": "deleted", "path": path}
        except Exception as exc:
            return {"error": str(exc)}

    def run_simulation(top_module: str = "") -> dict[str, Any]:
        """Compile and simulate the Verilog project and return console logs and signal summary.
        Args:
            top_module: Optional testbench module name to simulate (auto-detected if empty).
        """
        files = _read_all_verilog(ws)
        res = simulate_project(files, top_module=top_module or None)
        summary = {
            "success": res.get("success", False),
            "top_module": res.get("top_module"),
            "end_time": res.get("end_time"),
            "logs": res.get("logs", [])[:60],
            "errors": res.get("errors", []),
            "signal_count": len(res.get("signals", [])),
        }
        return {"_full": res, "summary": summary}

    def elaborate_design(top_module: str = "") -> dict[str, Any]:
        """Elaborate a Verilog RTL module into a hardware netlist (ports, flip-flops, combinational blocks, submodules).
        Args:
            top_module: Optional RTL module name to elaborate (auto-detected if empty).
        """
        files = _read_all_verilog(ws)
        res = elaborate_project(files, top_module=top_module or None)
        summary = {
            "success": res.get("success", False),
            "module": res.get("module"),
            "stats": res.get("stats"),
            "errors": res.get("errors", []),
        }
        return {"_full": res, "summary": summary}

    tool_map = {
        "list_files": list_files,
        "read_file": read_file,
        "write_file": write_file,
        "delete_file": delete_file,
        "run_simulation": run_simulation,
        "elaborate_design": elaborate_design,
    }

    # Build conversation contents
    contents: list[types.Content] = []
    if history:
        for turn in history[-8:]:
            role = "user" if turn.get("role") == "user" else "model"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=turn.get("content", ""))]))
    user_prompt = prompt
    if active_file:
        ctx_snippet = active_content if active_content is not None else ""
        if len(ctx_snippet) > 8000:
            ctx_snippet = ctx_snippet[:8000] + "\n// ... (truncated)"
        user_prompt = f"[Currently open file: `{active_file}`]\n```verilog\n{ctx_snippet}\n```\n\nUser request: {prompt}"
    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)]))

    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=list(tool_map.values()),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.2,
    )

    fallback_models = [model] + [
        m for m in ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite")
        if m != model
    ]

    max_turns = 8
    sent_message = False
    active_model = model
    try:
        for _ in range(max_turns):
            response = None
            last_exc: Exception | None = None
            for cand_model in fallback_models:
                for attempt in range(2):
                    try:
                        response = client.models.generate_content(
                            model=cand_model,
                            contents=contents,
                            config=config,
                        )
                        active_model = cand_model
                        last_exc = None
                        break
                    except Exception as exc:
                        last_exc = exc
                        err_str = str(exc)
                        if "404" in err_str or "NOT_FOUND" in err_str:
                            break  # Try next fallback model immediately
                        is_transient = any(k in err_str for k in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED"))
                        if not is_transient:
                            raise
                        wait_s = 1 if attempt == 0 else 2
                        reason = "rate limited (429)" if ("429" in err_str or "RESOURCE_EXHAUSTED" in err_str) else "busy (503)"
                        if attempt == 0:
                            yield {"type": "status", "content": f"{cand_model} {reason}, retrying in {wait_s}s..."}
                            time.sleep(wait_s)
                        else:
                            yield {"type": "status", "content": f"{cand_model} still {reason}, trying fallback model..."}
                if response is not None:
                    break
            if response is None and last_exc is not None:
                raise last_exc

            candidate = response.candidates[0] if response.candidates else None
            if not candidate or not candidate.content:
                finish_r = getattr(candidate, "finish_reason", None) if candidate else None
                yield {"type": "error", "message": f"Empty response from model (finish_reason={finish_r})."}
                sent_message = True
                break

            contents.append(candidate.content)
            parts = candidate.content.parts or []

            func_calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
            text_parts = [p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False)]
            if not text_parts and getattr(response, "text", None):
                text_parts = [response.text]

            if text_parts and not func_calls:
                yield {"type": "message", "content": "\n".join(text_parts)}
                sent_message = True
                break

            if text_parts and func_calls:
                yield {"type": "status", "content": "\n".join(text_parts)}

            if not func_calls:
                # Model returned no text and no tool calls; request a concise text answer without tools
                break

            func_response_parts: list[types.Part] = []
            for fc in func_calls:
                fname = fc.name
                fargs = dict(fc.args or {})
                yield {"type": "tool_call", "name": fname, "args": fargs}

                fn = tool_map.get(fname)
                if not fn:
                    result_for_llm = {"error": f"Unknown tool: {fname}"}
                else:
                    raw_res = fn(**fargs)
                    if fname in ("run_simulation", "elaborate_design"):
                        full_res = raw_res["_full"]
                        result_for_llm = raw_res["summary"]
                        if fname == "run_simulation":
                            yield {"type": "simulation_result", "data": full_res}
                        else:
                            yield {"type": "elaboration_result", "data": full_res}
                    else:
                        result_for_llm = raw_res
                        if fname in ("write_file", "delete_file"):
                            yield {"type": "workspace_changed", "path": fargs.get("path", ""), "action": fname}

                yield {"type": "tool_result", "name": fname, "result": result_for_llm}
                func_response_parts.append(
                    types.Part.from_function_response(name=fname, response=result_for_llm)
                )

            contents.append(types.Content(role="user", parts=func_response_parts))

        if not sent_message:
            contents.append(types.Content(
                role="user",
                parts=[types.Part.from_text(text="Provide your final concise answer summarizing what you found or built.")],
            ))
            final_resp = client.models.generate_content(
                model=active_model,
                contents=contents,
                config=types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT, temperature=0.2),
            )
            final_text = getattr(final_resp, "text", None) or ""
            if final_text.strip():
                yield {"type": "message", "content": final_text.strip()}
            else:
                yield {"type": "error", "message": "Agent completed tool calls but the model returned an empty final response."}
    except Exception as exc:
        yield {"type": "error", "message": f"Agent error: {exc}"}

    yield {"type": "done"}
