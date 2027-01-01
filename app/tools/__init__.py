"""Generic tool architecture for extensible bot capabilities."""

from app.tools.admin_bash import AdminBashExecuteTool
from app.tools.discipline import DisciplineUserTool
from app.tools.admin_tools import (
    DeleteMessageTool,
    GetBotStatsTool,
    GroupSettingsTool,
    ListActiveChatsTool,
    ModerationTool,
    PurgeMessagesTool,
    SuperAdminTool,
)
from app.tools.base import Tool, ToolRegistry, ToolResult, ToolSchema
from app.tools.calculator import CalculatorTool
from app.tools.host_status import CheckHostStatusTool
from app.tools.prices import CryptoPriceTool, IranPriceTool
from app.tools.scheduled_tasks import ManageScheduledTasksTool
from app.tools.search import WebSearchTool
from app.tools.stars_tools import TelegramGiftsTool, TelegramStarsTool
from app.tools.suggestions import RecordSuggestionTool
from app.tools.telegram_tools import (
    ChatBoostsTool,
    MessageReactionTool,
    SendChecklistTool,
)
from app.tools.user_memory import ManageUserMemoryTool, SaveUserMemoryTool
from app.tools.voice import TranscribeVoiceTool
from app.tools.weather import WeatherTool
from app.tools.web_fetch import WebFetchTool
from app.tools.wiki import WikiTool

__all__ = [
    "AdminBashExecuteTool",
    "CalculatorTool",
    "ChatBoostsTool",
    "CheckHostStatusTool",
    "CryptoPriceTool",
    "DeleteMessageTool",
    "DisciplineUserTool",
    "GetBotStatsTool",
    "GroupSettingsTool",
    "IranPriceTool",
    "ListActiveChatsTool",
    "ManageScheduledTasksTool",
    "ManageUserMemoryTool",
    "MessageReactionTool",
    "ModerationTool",
    "PurgeMessagesTool",
    "RecordSuggestionTool",
    "SaveUserMemoryTool",
    "SendChecklistTool",
    "SuperAdminTool",
    "TelegramGiftsTool",
    "TelegramStarsTool",
    "Tool",
    "ToolRegistry",
    "ToolResult",
    "ToolSchema",
    "TranscribeVoiceTool",
    "WeatherTool",
    "WebFetchTool",
    "WebSearchTool",
    "WikiTool",
]
