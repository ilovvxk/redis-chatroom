class ChatError(Exception):
    """业务异常基类。"""


class ValidationError(ChatError):
    """输入校验失败。"""


class NicknameBusy(ChatError):
    """昵称已被在线用户占用。"""


class AccountDisabled(ChatError):
    """账号被禁用。"""


class SpamError(ChatError):
    """重复内容触发限流。"""

    def __init__(self, remaining: int):
        super().__init__(f"重复内容，请 {remaining} 秒后再试")
        self.remaining = remaining


class DatabaseUnavailable(ChatError):
    """MySQL 不可用（降级场景）。"""


class NotArchivedYet(ChatError):
    """要翻页的锚点消息还在归档队列里。"""
