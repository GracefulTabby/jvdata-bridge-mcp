"""スタンドアロンjvdata bridgeサーバーのFastMCP構成ルート。"""

from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime, timezone
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from jvdata_bridge_mcp.async_runtime import run_async
from jvdata_bridge_mcp.config import DEFAULT_HTTP_PATH, JvDataSettings, normalize_http_path
from jvdata_bridge_mcp.database import JvDataDatabase
from jvdata_bridge_mcp.knowledge_resources import load_knowledge_resources
from jvdata_bridge_mcp.sql_gateway import JvDataSqlGateway
from jvdata_bridge_mcp.tools.all import build_all_tools

logger = logging.getLogger(__name__)

SERVER_NAME: str = "jvdata-bridge-mcp"
DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765
Transport = Literal["stdio", "streamable-http"]


def _wrap_with_bearer_token(app: ASGIApp, expected_token: str) -> ASGIApp:
    """/health以外のHTTPリクエストにBearerトークン認証を要求するASGIラッパー。"""

    expected_bytes = expected_token.encode("utf-8")

    async def guarded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("path") == "/health":
            await app(scope, receive, send)
            return

        auth_value: bytes | None = None
        for header_name, header_val in scope.get("headers", ()):
            if header_name.lower() == b"authorization":
                auth_value = header_val
                break

        authorized = False
        if auth_value is not None:
            prefix = b"bearer "
            if len(auth_value) > len(prefix) and auth_value[: len(prefix)].lower() == prefix:
                candidate = auth_value[len(prefix) :].strip()
                authorized = secrets.compare_digest(candidate, expected_bytes)

        if not authorized:
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        await app(scope, receive, send)

    return guarded


def create_server(
    database: JvDataDatabase | None = None,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    http_path: str | None = None,
    instance_id: str | None = None,
    started_at: str | None = None,
) -> FastMCP:
    """スタンドアロンFastMCPサーバーを作成する。

    サーバーは設計上、1つのデータソースだけを使用する。接続元アプリケーションの実装や
    無関係な外部モジュールを調べたり、複数のデータ経路から選択したりしない。
    """

    if not host.strip():
        raise ValueError("host must not be empty")
    if not 1 <= port <= 65_535:
        raise ValueError("port must be between 1 and 65535")
    resolved_instance_id = instance_id or secrets.token_hex(16)
    resolved_started_at = started_at or datetime.now(timezone.utc).isoformat()
    if not resolved_instance_id.strip():
        raise ValueError("instance_id must not be empty")
    if not resolved_started_at.strip():
        raise ValueError("started_at must not be empty")

    resolved_database: JvDataDatabase = database or JvDataDatabase(JvDataSettings.from_env())
    resolved_http_path = normalize_http_path(
        http_path if http_path is not None else resolved_database.settings.http_path
    )
    server = FastMCP(
        SERVER_NAME,
        host=host,
        port=port,
        streamable_http_path=resolved_http_path,
        instructions=(
            "予想・レビュー前にknowledge_listで関連ナレッジを探し、knowledge_read(uri)で本文を読んでください。"
            "本文のURI・content_sha256・supporting_evidence_periodsを記録し、根拠期間と適用範囲を確認してください。"
            "未発走レースの評価はrace_forecast_context（過去走・調教追い切り・展開・コース・血統・当日観察を一括取得）"
            "を中心に組み立て、オッズ照会（odds_table）の前に市場なし評価を固定してください。"
        ),
    )
    public_resources = load_knowledge_resources()
    public_tools = build_all_tools(
        resolved_database,
        JvDataSqlGateway(resolved_database),
        knowledge_resources=public_resources,
    )

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)
    async def health_check(_: Request) -> JSONResponse:
        """DBへ問い合わせずに、プロセスと公開ツール構成の状態を返す。"""

        return JSONResponse(
            {
                "status": "ok",
                "server": SERVER_NAME,
                "tool_count": len(public_tools),
                "resource_count": len(public_resources),
                "pid": os.getpid(),
                "host": host,
                "port": port,
                "started_at": resolved_started_at,
                "instance_id": resolved_instance_id,
                "transport": "streamable-http",
            }
        )

    for tool in public_tools:
        server.add_tool(
            tool,
            annotations=ToolAnnotations(
                readOnlyHint=True,
                destructiveHint=False,
                idempotentHint=True,
                openWorldHint=False,
            ),
        )
    for resource in public_resources:
        server.add_resource(resource)
    return server


def run_server(
    transport: Transport,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    http_path: str | None = None,
    http_bearer_token: str | None = None,
    instance_id: str | None = None,
    started_at: str | None = None,
) -> None:
    """stdioまたはStreamable HTTPでサーバーを起動する。"""

    settings = JvDataSettings.from_env()
    resolved_http_path = normalize_http_path(http_path if http_path is not None else settings.http_path)
    resolved_bearer_token = http_bearer_token if http_bearer_token is not None else settings.http_bearer_token
    server: FastMCP = create_server(
        JvDataDatabase(settings),
        host=host,
        port=port,
        http_path=resolved_http_path,
        instance_id=instance_id,
        started_at=started_at,
    )
    logger.info("Starting %s with %s transport", SERVER_NAME, transport)
    if transport == "stdio":
        run_async(server.run_stdio_async)
    elif transport == "streamable-http":

        async def serve_http() -> None:
            import uvicorn

            asgi_app: ASGIApp = server.streamable_http_app()
            if resolved_bearer_token:
                asgi_app = _wrap_with_bearer_token(asgi_app, resolved_bearer_token)
            config = uvicorn.Config(
                asgi_app,
                host=server.settings.host,
                port=server.settings.port,
                log_level=server.settings.log_level.lower(),
                access_log=(resolved_http_path == DEFAULT_HTTP_PATH),
            )
            await uvicorn.Server(config).serve()

        run_async(serve_http)
    else:
        raise ValueError(f"unsupported transport: {transport}")


def main() -> None:
    """モジュールを直接実行した場合にstdioで起動する。"""

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    run_server("stdio")


if __name__ == "__main__":
    main()
