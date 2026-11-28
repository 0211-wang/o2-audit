"""Offline local HTTP server and REST API for the O2 product console."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, unquote, urlparse

from .store import ProductError, ProductStore


_UI_HTML_PATH = Path(__file__).resolve().parent / "ui.html"
_MAX_BODY_BYTES = 64 * 1024 * 1024


class ProductHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, store: ProductStore, *, quiet: bool = False):
        self.store = store
        self.quiet = quiet
        super().__init__(server_address, ProductRequestHandler)


class ProductRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def store(self) -> ProductStore:
        return self.server.store  # type: ignore[attr-defined]

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if not getattr(self.server, "quiet", False):
            super().log_message(format, *args)

    def _send_bytes(
        self,
        body: bytes,
        *,
        status: int = HTTPStatus.OK,
        content_type: str = "application/octet-stream",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: dict, *, status: int = HTTPStatus.OK) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send_bytes(encoded, status=status, content_type="application/json; charset=utf-8")

    def _read_json_body(self) -> dict:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ProductError("非法的 Content-Length", code="invalid_content_length") from exc
        if length < 0 or length > _MAX_BODY_BYTES:
            raise ProductError("请求体超过 64 MiB 限制", code="payload_too_large", status_code=413)
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProductError(f"请求体不是合法 JSON: {exc}", code="invalid_json_body") from exc
        if not isinstance(data, dict):
            raise ProductError("请求体必须是 JSON 对象", code="invalid_json_body")
        return data

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=False)

        def qparam(name: str, default: str = "") -> str:
            values = qs.get(name)
            return values[0] if values else default

        try:
            # Static UI
            if method == "GET" and path in ("/", "/index.html"):
                html = _UI_HTML_PATH.read_bytes()
                self._send_bytes(html, content_type="text/html; charset=utf-8")
                return

            if method == "GET" and path == "/api/health":
                self._send_json({"ok": True, "workspace": str(self.store.workspace)})
                return

            if method == "GET" and path == "/api/overview":
                self._send_json(self.store.get_overview())
                return

            if method == "GET" and path == "/api/ledger":
                self._send_json(self.store.get_coverage_ledger())
                return

            if method == "GET" and path == "/api/ledger/export":
                fmt = qparam("format", "json")
                data, media_type, filename = self.store.export_coverage_ledger(fmt=fmt)
                self._send_bytes(
                    data,
                    content_type=media_type,
                    extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
                return

            parts = [unquote(seg) for seg in path.strip("/").split("/") if seg]
            if len(parts) < 2 or parts[0] != "api":
                raise ProductError(f"未知接口: {path}", code="not_found", target=path, status_code=404)

            resource = parts[1]

            # ---------------- Rules ----------------
            if resource == "rules":
                if method == "GET" and len(parts) == 2:
                    self._send_json(
                        self.store.list_rules(
                            query=qparam("q"),
                            version=qparam("version"),
                            family=qparam("family"),
                        )
                    )
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "import":
                    body = self._read_json_body()
                    self._send_json(
                        self.store.import_rules(
                            rules_path=body.get("rules_path"),
                            rules_jsonl=body.get("rules_jsonl"),
                            source_name=body.get("source_name"),
                        )
                    )
                    return
                if method == "GET" and len(parts) == 4:
                    self._send_json(self.store.get_rule_detail(parts[2], parts[3]))
                    return

            # ---------------- Builds ----------------
            if resource == "builds":
                if method == "GET" and len(parts) == 2:
                    self._send_json(self.store.list_builds())
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "impact":
                    body = self._read_json_body()
                    self._send_json(
                        self.store.analyze_build_impact(
                            before_config=body.get("before_config"),
                            after_config=body.get("after_config"),
                            rule_keys=body.get("rule_keys"),
                        )
                    )
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "single":
                    body = self._read_json_body()
                    rule_id = body.get("rule_id")
                    rule_version = body.get("rule_version")
                    if not rule_id or not rule_version:
                        raise ProductError("请指定 rule_id 与 rule_version", code="missing_rule_key", target="单条构建")
                    self._send_json(
                        self.store.build_single_rule(
                            rule_id=str(rule_id),
                            rule_version=str(rule_version),
                            config_path=body.get("config_path"),
                            config_json=body.get("config_json"),
                            auto_register=bool(body.get("auto_register", False)),
                        )
                    )
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "batch":
                    body = self._read_json_body()
                    limit_val = body.get("limit")
                    if isinstance(limit_val, str) and limit_val.strip():
                        try:
                            limit_val = int(limit_val)
                        except ValueError as exc:
                            raise ProductError("limit 必须是整数", code="invalid_limit", target="批量构建") from exc
                    elif limit_val == "":
                        limit_val = None
                    self._send_json(
                        self.store.build_batch(
                            source=body.get("source", "registry"),
                            rules_path=body.get("rules_path"),
                            rules_jsonl=body.get("rules_jsonl"),
                            config_path=body.get("config_path"),
                            config_json=body.get("config_json"),
                            limit=limit_val,
                            retry_failed=bool(body.get("retry_failed", False)),
                            rule_keys=body.get("rule_keys"),
                            auto_register=bool(body.get("auto_register", False)),
                            label=body.get("label"),
                        )
                    )
                    return
                if method == "GET" and len(parts) == 3:
                    self._send_json(self.store.get_batch_detail(parts[2], status_filter=qparam("status") or None))
                    return
                if method == "POST" and len(parts) == 4 and parts[3] == "resume":
                    body = self._read_json_body()
                    limit_val = body.get("limit")
                    if isinstance(limit_val, str) and limit_val.strip():
                        limit_val = int(limit_val)
                    elif limit_val == "":
                        limit_val = None
                    self._send_json(self.store.resume_batch(parts[2], limit=limit_val))
                    return
                if method == "POST" and len(parts) == 4 and parts[3] == "retry":
                    self._send_json(self.store.retry_batch(parts[2]))
                    return

            # ---------------- Versions ----------------
            if resource == "versions":
                if method == "GET" and len(parts) == 2:
                    self._send_json(self.store.list_versions())
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "register":
                    body = self._read_json_body()
                    self._send_json(
                        self.store.register_version(
                            artifacts_path=body.get("artifacts_path"),
                            build_run_id=body.get("build_run_id"),
                            label=body.get("label"),
                        )
                    )
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "activate":
                    body = self._read_json_body()
                    self._send_json(
                        self.store.activate_version(
                            sha256=body.get("sha256", ""),
                            expected_active=body.get("expected_active"),
                        )
                    )
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "rollback":
                    body = self._read_json_body()
                    self._send_json(
                        self.store.rollback_version(
                            sha256=body.get("sha256", ""),
                            expected_active=body.get("expected_active"),
                        )
                    )
                    return

            # ---------------- Audit Runs & Evidence ----------------
            if resource == "runs":
                if method == "GET" and len(parts) == 2:
                    self._send_json(self.store.list_runs())
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "infer":
                    body = self._read_json_body()
                    input_path = body.get("input_path")
                    if not input_path:
                        raise ProductError("请提供审核输入 JSONL 路径 input_path", code="missing_input_path", target="运行审核")
                    self._send_json(
                        self.store.run_infer(
                            input_path=str(input_path),
                            artifacts_path=body.get("artifacts_path") or None,
                            label=body.get("label") or None,
                        )
                    )
                    return
                if method == "POST" and len(parts) == 3 and parts[2] == "import":
                    body = self._read_json_body()
                    if not body.get("input_path") or not body.get("predictions_path"):
                        raise ProductError("导入运行需要 input_path 和 predictions_path", code="missing_paths", target="导入审核结果")
                    self._send_json(
                        self.store.import_run(
                            input_path=str(body["input_path"]),
                            predictions_path=str(body["predictions_path"]),
                            trace_path=body.get("trace_path") or None,
                            artifacts_path=body.get("artifacts_path") or None,
                            label=body.get("label") or None,
                        )
                    )
                    return
                if method == "GET" and len(parts) == 4 and parts[3] == "units":
                    self._send_json(self.store.get_run_units(parts[2]))
                    return
                if method == "GET" and len(parts) == 5 and parts[3] == "units":
                    self._send_json(self.store.get_unit_detail(parts[2], parts[4]))
                    return
                if method == "GET" and len(parts) == 5 and parts[3] == "materials":
                    data, media_type, filename = self.store.read_run_material(parts[2], parts[4])
                    self._send_bytes(
                        data,
                        content_type=media_type,
                        extra_headers={"Content-Disposition": f'inline; filename="{filename}"'},
                    )
                    return
                if method == "GET" and len(parts) == 4 and parts[3] == "export":
                    fmt = qparam("format", "json")
                    data, media_type, filename = self.store.export_run(parts[2], fmt=fmt)
                    self._send_bytes(
                        data,
                        content_type=media_type,
                        extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                    )
                    return

            # ---------------- Plugins ----------------
            if resource == "plugins":
                if method == "GET" and len(parts) == 2:
                    self._send_json(self.store.list_plugins())
                    return
                if (method in ("PATCH", "PUT") and len(parts) == 3) or (
                    method == "POST" and len(parts) == 4 and parts[3] == "toggle"
                ):
                    body = self._read_json_body()
                    if "enabled" not in body or type(body["enabled"]) is not bool:
                        raise ProductError("请求体必须包含布尔值 enabled", code="invalid_enabled_flag", target=parts[2])
                    self._send_json(self.store.set_plugin_enabled(parts[2], body["enabled"]))
                    return

            # ---------------- Evaluations ----------------
            if resource == "evaluations":
                if method == "GET" and len(parts) == 2:
                    self._send_json(self.store.list_evaluations())
                    return
                if method == "POST" and len(parts) == 2:
                    body = self._read_json_body()
                    timeout_val = body.get("timeout_seconds")
                    if timeout_val == "":
                        timeout_val = None
                    elif timeout_val is not None:
                        timeout_val = float(timeout_val)
                    self._send_json(
                        self.store.run_evaluation(
                            run_id=body.get("run_id") or None,
                            baseline_run_id=body.get("baseline_run_id") or None,
                            inputs_path=body.get("inputs_path") or None,
                            outputs_path=body.get("outputs_path") or None,
                            baseline_outputs_path=body.get("baseline_outputs_path") or None,
                            references_path=body.get("references_path") or None,
                            repair_inputs_path=body.get("repair_inputs_path") or None,
                            plugins=body.get("plugins"),
                            timeout_seconds=timeout_val,
                        )
                    )
                    return
                if method == "GET" and len(parts) == 3:
                    self._send_json(self.store.get_evaluation(parts[2]))
                    return
                if method == "GET" and len(parts) == 4 and parts[3] == "export":
                    fmt = qparam("format", "json")
                    data, media_type, filename = self.store.export_evaluation(parts[2], fmt=fmt)
                    self._send_bytes(
                        data,
                        content_type=media_type,
                        extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                    )
                    return

            raise ProductError(f"不支持的路由或方法: {method} {path}", code="not_found", target=path, status_code=404)
        except ProductError as exc:
            self._send_json(exc.to_payload(), status=exc.status_code)
        except (OSError, ValueError, sqlite3.Error) as exc:
            err = ProductError(str(exc), code="internal_error", target=path, status_code=400)
            self._send_json(err.to_payload(), status=err.status_code)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")


def create_server(
    workspace: Path | str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    official_dir: Path | str | None = None,
    plugin_dir: Path | str | None = None,
    quiet: bool = False,
) -> ProductHTTPServer:
    store = ProductStore(workspace, official_dir=official_dir, plugin_dir=plugin_dir)
    return ProductHTTPServer((host, port), store, quiet=quiet)


def serve_command(args) -> int:
    server = create_server(
        args.workspace,
        host=args.host,
        port=args.port,
        official_dir=args.official_dir,
        plugin_dir=args.plugin_dir,
        quiet=False,
    )
    actual_host, actual_port = server.server_address
    print(
        json.dumps(
            {
                "status": "listening",
                "url": f"http://{actual_host}:{actual_port}",
                "workspace": str(server.store.workspace),
                "plugin_dir": str(server.store.plugins_dir),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
