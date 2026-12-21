from ..model import Kind
from . import claude, codex
from .base import Agent

AGENTS: dict[Kind, Agent] = {Kind.CLAUDE: claude, Kind.CODEX: codex}
