"""OmniDoc Pro worker: runs inside the virtualenv where omnidoc-pro is installed.

Reads one absolute file path per stdin line, writes one JSON line per file:
{"ok": bool, "markdown": str, "engine": str, "status": str, "errors": [...], "warnings": [...]}
argv[1] == "enhanced" turns on --enhanced-md. Offline, no LLM, deep-first with
MarkItDown fallback (the CLI defaults).
"""
import json, os, sys, tempfile, traceback, io, contextlib

enhanced = len(sys.argv) > 1 and sys.argv[1] == "enhanced"
os.chdir(tempfile.mkdtemp(prefix="omnidoc_out_"))
from omnidoc import get_controller, OmniDocConfig
from omnidoc.core.document import ConversionStatus

ctl = get_controller()
out = sys.stdout
for line in sys.stdin:
    path = line.strip()
    if not path:
        continue
    cfg = OmniDocConfig(output_fmt="md", enhanced_md=enhanced, deep_first=True,
                        allow_fallback=True, offline_mode=True)
    cfg.llm.enabled = False
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            r = ctl.convert(path, cfg)
        ok = r.status in (ConversionStatus.OK, ConversionStatus.DEGRADED)
        rec = {"ok": ok, "markdown": r.markdown or "", "engine": r.engine,
               "status": str(getattr(r.status, "value", r.status)),
               "errors": list(r.errors), "warnings": list(r.warnings),
               "fallback_used": bool(getattr(r, "fallback_used", False))}
    except Exception as e:
        rec = {"ok": False, "markdown": "", "engine": "", "status": "exception",
               "errors": [f"{type(e).__name__}: {e}", traceback.format_exc()[-800:]], "warnings": []}
    out.write(json.dumps(rec, ensure_ascii=False) + "\n")
    out.flush()
