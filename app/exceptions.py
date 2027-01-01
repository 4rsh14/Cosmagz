"""Domain exceptions for کسمگز (cosmagz).

Each error carries an optional ``user_message`` that is safe to show to
Telegram users. Technical details must go to logs, never to users.
"""


class CosmagzError(Exception):
    """Base class for all domain errors."""

    user_message: str = "متأسفانه مشکلی پیش آمد. لطفاً کمی بعد دوباره تلاش کنید."

    def __init__(self, message: str | None = None, user_message: str | None = None) -> None:
        super().__init__(message or self.__class__.__name__)
        if user_message is not None:
            self.user_message = user_message


class ConfigurationError(CosmagzError):
    """Missing or invalid configuration (startup should fail fast)."""

    user_message = "پیکربندی ربات ناقص است. با مدیر سیستم تماس بگیرید."


class ForbiddenError(CosmagzError):
    """Authorization failure (e.g. non-admin calling admin commands)."""

    user_message = "شما اجازه استفاده از این دستور را ندارید."


class UserNotFoundError(CosmagzError):
    user_message = "کاربر مورد نظر پیدا نشد."


class GroupNotFoundError(CosmagzError):
    user_message = "گروه مورد نظر پیدا نشد."


class UserStateError(CosmagzError):
    """Operation not allowed for the user's current state (banned/disabled)."""

    user_message = "این عملیات برای وضعیت فعلی کاربر مجاز نیست."


class PlanNotFoundError(CosmagzError):
    user_message = "چنین پلانی وجود ندارد."


# ---------------------------------------------------------------------------
# Quota / rate limiting
# ---------------------------------------------------------------------------


class QuotaExceededError(CosmagzError):
    _default_user_message = (
        "⚠️ سقف استفاده شما از کسمگز در این دوره به پایان رسیده است!\n\n"
        "برای ادامه گفتگو و افزایش سهمیه، می‌تونی با دونیت کردن از طریق لینک زیر پلنت رو ارتقا بدی:\n"
        "🔗 https://daramet.com/qvkem\n\n"
        "💎 تعرفه پلن‌های اشتراک:\n"
        "🔹 پلن Pro (۱۰۰ پیام در ۵ ساعت):\n"
        "• ۱ هفته: ۵۰،۰۰۰ تومان | ۱ ماه: ۱۵۰،۰۰۰ تومان | ۳ ماه: ۳۷۵،۰۰۰ تومان | ۶ ماه: ۶۷۵،۰۰۰ تومان\n\n"
        "🔹 پلن Plus (۲۵۰ پیام در ۵ ساعت):\n"
        "• ۱ هفته: ۱۳۰،۰۰۰ تومان | ۱ ماه: ۳۹۰،۰۰۰ تومان | ۳ ماه: ۹۷۵،۰۰۰ تومان | ۶ ماه: ۱،۷۵۵،۰۰۰ تومان\n\n"
        "🔹 پلن Ultra (۵۰۰ پیام در ۵ ساعت - بدون لیمیت هفتگی):\n"
        "• ۱ هفته: ۲۵۰،۰۰۰ تومان | ۱ ماه: ۷۵۰،۰۰۰ تومان | ۳ ماه: ۱،۸۷۵،۰۰۰ تومان | ۶ ماه: ۳،۳۷۵،۰۰۰ تومان\n\n"
        "📌 نکته بسیار مهم: موقع پرداخت حتماً آیدی تلگرام خودت را در توضیحات بنویس تا اشتراکت فعال بشه."
    )

    def __init__(
        self,
        message: str = "quota exceeded",
        *,
        user_message: str | None = None,
        retry_after_seconds: int | None = None,
        period_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
        self.period_type = period_type
        self.user_message = user_message or self._default_user_message


class RateLimitExceededError(CosmagzError):
    """Too many requests in a short window."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"rate limit exceeded, retry after {retry_after:.1f}s")
        self.retry_after = retry_after
        self.user_message = "کمی آرام‌تر! چند لحظه صبر کنید و دوباره امتحان کنید."


# ---------------------------------------------------------------------------
# AI providers
# ---------------------------------------------------------------------------


class ProviderError(CosmagzError):
    user_message = "سرویس هوش مصنوعی در دسترس نیست. لطفاً کمی بعد دوباره تلاش کنید."


class ProviderTimeoutError(ProviderError):
    user_message = "پاسخ‌گیری از سرویس هوش مصنوعی طول کشید. دوباره تلاش کنید."


class ModelUnavailableError(ProviderError):
    user_message = "مدل درخواستی در دسترس نیست."


class InvalidProviderResponseError(ProviderError):
    user_message = "پاسخ نامعتبر از سرویس هوش مصنوعی دریافت شد."


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


class EmptyResponseError(CosmagzError):
    """Model returned nothing usable."""

    user_message = "پاسخی تولید نشد. دوباره تلاش کنید."