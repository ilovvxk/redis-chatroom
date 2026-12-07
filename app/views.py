"""视图层：只做参数校验、模板渲染与 Cookie 处理。

本文件不允许 import redis / pymysql / 任何 infra 模块，
全部读写都经由 app.services。
"""

from flask import Blueprint, g, jsonify, redirect, render_template, request, url_for

from app.config import Config
from app.services import auth_service, history_service, realtime_service
from app.services.errors import (
    AccountDisabled,
    DatabaseUnavailable,
    NicknameBusy,
    NotArchivedYet,
    SpamError,
    ValidationError,
)

bp = Blueprint("main", __name__)


@bp.before_request
def load_session():
    g.nickname = None
    g.token = None
    token = request.cookies.get(Config.TOKEN_COOKIE)
    if token:
        nickname = auth_service.resolve_session(token)
        if nickname:
            g.nickname = nickname
            g.token = token


@bp.after_request
def refresh_cookie(response):
    # 滑动续期：只要请求带有效令牌，就把浏览器 Cookie 的 30 分钟重新计时。
    if getattr(g, "token", None):
        response.set_cookie(
            Config.TOKEN_COOKIE,
            g.token,
            max_age=Config.TOKEN_TTL,
            httponly=True,
            samesite="Lax",
        )
    return response


@bp.get("/")
def index():
    return redirect(url_for("main.chat") if g.nickname else url_for("main.login"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.nickname:
        return redirect(url_for("main.chat"))

    error = None
    if request.method == "POST":
        try:
            result = auth_service.login(
                request.form.get("nickname", ""), request.remote_addr or "-"
            )
        except (ValidationError, NicknameBusy, AccountDisabled) as exc:
            error = str(exc)
        else:
            response = redirect(url_for("main.chat"))
            response.set_cookie(
                Config.TOKEN_COOKIE,
                result["token"],
                max_age=Config.TOKEN_TTL,
                httponly=True,
                samesite="Lax",
            )
            return response

    return render_template(
        "login.html",
        error=error,
        expired=request.args.get("reason") == "expired",
        max_nickname=Config.MAX_NICKNAME,
    )


@bp.get("/chat")
def chat():
    if not g.nickname:
        return redirect(url_for("main.login", reason="expired"))

    degraded = realtime_service.mysql_degraded()
    try:
        hot_messages = realtime_service.get_hot(Config.FIRST_SCREEN)
    except DatabaseUnavailable:
        hot_messages = []
        degraded = True

    return render_template(
        "chat.html",
        messages=list(reversed(hot_messages)),  # 模板按时间正序渲染
        online=realtime_service.online_members(),
        degraded=degraded,
        nickname=g.nickname,
        max_content=Config.MAX_CONTENT,
        page_size=Config.PAGE_SIZE,
        spam_seconds=Config.SPAM_TTL,
        heartbeat_seconds=Config.HEARTBEAT_SECONDS,
        token_minutes=Config.TOKEN_TTL // 60,
    )


@bp.post("/logout")
def logout():
    if g.token and g.nickname:
        auth_service.logout(g.token, g.nickname, request.remote_addr or "-")
    response = redirect(url_for("main.login"))
    response.delete_cookie(Config.TOKEN_COOKIE)
    return response


@bp.post("/api/send")
def api_send():
    if not g.nickname:
        return jsonify({"ok": False, "code": "auth", "error": "登录已过期，请重新登录"}), 401

    payload = request.get_json(silent=True) or {}
    try:
        message = realtime_service.send_message(g.nickname, payload.get("content", ""))
    except ValidationError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except SpamError as exc:
        return jsonify(
            {"ok": False, "error": str(exc), "remaining": exc.remaining}
        ), 429

    return jsonify({"ok": True, "message": message})


@bp.get("/api/latest")
def api_latest():
    if not g.nickname:
        return jsonify({"ok": False, "code": "auth", "error": "登录已过期"}), 401

    after_ts = request.args.get("after_ts", type=int) or 0
    try:
        messages = realtime_service.get_hot(Config.HOT_WINDOW)
    except DatabaseUnavailable:
        return jsonify(
            {"ok": False, "code": "degraded", "error": "MySQL 暂不可用，无法回源历史消息"}
        ), 503

    if after_ts:
        messages = [item for item in messages if item["sent_at"] > after_ts]
    return jsonify(
        {
            "ok": True,
            "messages": list(reversed(messages)),
            "degraded": realtime_service.mysql_degraded(),
        }
    )


@bp.get("/api/history")
def api_history():
    if not g.nickname:
        return jsonify({"ok": False, "code": "auth", "error": "登录已过期"}), 401

    anchor = request.args.get("anchor_idem") or None
    try:
        page = history_service.page_before(anchor, Config.PAGE_SIZE)
    except NotArchivedYet as exc:
        return jsonify({"ok": False, "code": "archiving", "error": str(exc)}), 409
    except DatabaseUnavailable as exc:
        return jsonify({"ok": False, "code": "degraded", "error": str(exc)}), 503

    return jsonify({"ok": True, **page})


@bp.get("/api/online")
def api_online():
    if not g.nickname:
        return jsonify({"ok": False, "code": "auth", "error": "登录已过期"}), 401

    members = realtime_service.online_members()
    return jsonify(
        {
            "ok": True,
            "count": len(members),
            "members": members,
            "degraded": realtime_service.mysql_degraded(),
        }
    )


@bp.post("/api/heartbeat")
def api_heartbeat():
    if not g.nickname:
        return jsonify({"ok": False, "code": "auth", "error": "登录已过期"}), 401

    realtime_service.touch(g.nickname)
    members = realtime_service.online_members()
    return jsonify(
        {
            "ok": True,
            "count": len(members),
            "degraded": realtime_service.mysql_degraded(),
        }
    )
