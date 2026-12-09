{%- if cookiecutter.use_pydantic_deep %}
# ruff: noqa: I001 - Imports structured for Jinja2 template conditionals
"""PydanticDeep assistant — deep agentic coding assistant.

PydanticDeep is built on PydanticAI and provides:
- Filesystem tools: ls, read_file, write_file, edit_file, glob, grep
- Task management: write_todos, planning subagent
- Subagent delegation
- Skills system (SKILL.md files)
- Memory persistence (MEMORY.md across sessions)
- Context file discovery (AGENTS.md, SOUL.md from workspace root)
- Built-in web search and web fetch

Workspace types (set via PYDANTIC_DEEP_BACKEND_TYPE):
  "state"   — In-memory ``StateWorkspace`` (default, no persistence)
  "daytona" — ``DaytonaWorkspace``, a Daytona cloud sandbox (isolated, cloud-native)
  "floo"    — ``FlooWorkspace``, a Floo sandbox (isolated, cloud-native; files
              live in a Floo workspace and a micro-VM attaches only while a
              command runs)

Configuration via settings:
  PYDANTIC_DEEP_BACKEND_TYPE  : "state" | "daytona" | "floo" (default: "state")
  FLOO_API_KEY                : Floo API key for the "floo" backend
              (``FlooWorkspace`` also accepts FLOO_KEY as an alias)
  PYDANTIC_DEEP_INCLUDE_SUBAGENTS : enable subagent delegation (default: True)
  PYDANTIC_DEEP_INCLUDE_SKILLS    : enable skills system (default: True)
  PYDANTIC_DEEP_INCLUDE_PLAN      : enable planner subagent (default: True)
  PYDANTIC_DEEP_INCLUDE_MEMORY    : enable persistent MEMORY.md (default: True)
  PYDANTIC_DEEP_INCLUDE_EXECUTE   : enable shell execution (default: False)
  PYDANTIC_DEEP_WEB_SEARCH        : enable built-in web search (default: True)
"""

import logging
from collections.abc import MutableMapping
from typing import Any, TypedDict

from pydantic_ai import Agent
{%- if cookiecutter.enable_rag or cookiecutter.enable_charts %}
from pydantic_ai import Tool as PAITool
{%- endif %}
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai_backends import StateBackend, StateWorkspace
from pydantic_deep import DeepAgentDeps, create_deep_agent

{%- if cookiecutter.use_openai_compatible %}
from app.agents.openai_compatible import build_openai_compatible_model
{%- endif %}
from app.agents.prompts import DEFAULT_SYSTEM_PROMPT
{%- if cookiecutter.enable_rag %}
from app.agents.prompts import get_system_prompt_with_rag
{%- if cookiecutter.enable_teams %}
from app.agents.tools.rag_tool import _active_kb_collections, search_knowledge_base
{%- else %}
from app.agents.tools.rag_tool import search_knowledge_base
{%- endif %}
{%- endif %}
{%- if cookiecutter.enable_charts %}
from app.agents.tools.chart_tool import create_chart_tool
{%- endif %}
from app.core.config import settings

logger = logging.getLogger(__name__)

_PROVIDER_PREFIXES: dict[str, str] = {
    "openai": "openai-responses",
    "anthropic": "anthropic",
    "google": "google-gla",  # Google AI (Gemini) via GOOGLE_API_KEY
    "openrouter": "openrouter",
}


class FlooWorkspace(StateWorkspace):
    """Workspace backed by a Floo sandbox, modeled on ``DaytonaWorkspace``.

    Floo sandboxes are provisioned with the ``floo-sandbox`` SDK
    (``pip install floo-sandbox``), whose ``Sandbox`` API mirrors Modal's:
    files live in a workspace that needs no machine, and a micro-VM attaches
    only while a command runs. The sandbox is created lazily on first use,
    the same way ``DaytonaWorkspace`` defers provisioning.

    The SDK reads its API key from ``FLOO_API_KEY`` (plus ``FLOO_ORG_ID`` for
    a personal key). As a convenience, a ``FLOO_KEY`` environment variable is
    accepted as an alias when ``FLOO_API_KEY`` is not set.
    """

    def __init__(self, sandbox_name: str = "pydantic-deep") -> None:
        super().__init__()
        self.sandbox_name = sandbox_name
        self._sandbox: Any = None

    @property
    def sandbox(self) -> Any:
        """The live Floo ``Sandbox``, created on first access."""
        if self._sandbox is None:
            import os

            if not os.environ.get("FLOO_API_KEY") and os.environ.get("FLOO_KEY"):
                os.environ["FLOO_API_KEY"] = os.environ["FLOO_KEY"]

            # Needs the `floo-sandbox` package, which the project depends on
            # when generated with the Floo sandbox backend.
            import floo_sandbox as modal

            app = modal.App.lookup("pydantic-deep", create_if_missing=True)
            self._sandbox = modal.Sandbox.create(
                app=app,
                name=self.sandbox_name,
                timeout=600,
            )
        return self._sandbox

    def terminate_sandbox(self) -> None:
        """Terminate the Floo sandbox, if one was created."""
        if self._sandbox is not None:
            self._sandbox.terminate()
            self._sandbox = None


class PydanticDeepContext(TypedDict, total=False):
    """Runtime context passed through the agent run."""

    user_id: str | None
    user_name: str | None
{%- if cookiecutter.enable_teams and cookiecutter.enable_rag %}
    # Resolved server-side from conversation.active_knowledge_base_ids — never from the LLM
    kb_collection_names: list[str]
{%- endif %}
    metadata: dict[str, Any]


{%- if cookiecutter.enable_rag %}


async def _rag_search(query: str, top_k: int = 5) -> str:
    """Search the knowledge base for relevant documents.

    Use this tool to find information from uploaded documents before answering
    user queries. Searches across all available collections automatically.
    Cite sources by referring to the document filename from the search results.

    Args:
        query: The search query string.
        top_k: Number of top results to retrieve (default: 5).

    Returns:
        Formatted string with search results including content and scores.
    """
    return await search_knowledge_base(query=query, top_k=top_k)


{%- endif %}




def to_model_messages(history: list[dict[str, str]] | None) -> list[ModelMessage]:
    """``{"role", "content"}`` dicts - as persisted conversations hold them - as messages."""
    messages: list[ModelMessage] = []
    for message in history or []:
        if message["role"] == "user":
            messages.append(ModelRequest(parts=[UserPromptPart(content=message["content"])]))
        elif message["role"] == "assistant":
            messages.append(ModelResponse(parts=[TextPart(content=message["content"])]))
    return messages


class PydanticDeepAssistant:
    """Deep agentic assistant powered by pydantic-deep.

    Wraps create_deep_agent() with web-app friendly defaults:
    - StateWorkspace by default (in-memory, ephemeral)
    - Optional DaytonaWorkspace for cloud-native sandboxes
    - Optional FlooWorkspace for Floo sandboxes
    - Conversation scoped by conversation_id (history_messages_path)
    - Non-interactive mode (no human-in-the-loop approval prompts)
    """

    def __init__(
        self,
        model_name: str | None = None,
        thinking_effort: str | None = None,
        conversation_id: str = "default",
        user_id: str | None = None,
        user_name: str | None = None,
        history_messages_path: str | None = None,
        workspace_documents: MutableMapping[str, StateBackend] | None = None,
    ):
        self.model_name = model_name or settings.AI_MODEL
        self.thinking_effort = thinking_effort
        self.conversation_id = conversation_id
        self.user_id = user_id
        self.user_name = user_name
        # Lets the project-scoped WS endpoint keep one history file per chat
        self._history_messages_path = history_messages_path
        # In-memory workspace documents that outlive this assistant: a run whose
        # message history names one attaches to it again, files and all.
        self._workspace_documents = workspace_documents
        self._agent: Agent | None = None
        self._deps: DeepAgentDeps | None = None

    def _get_model_string(self) -> str:
        """Build pydantic-ai model string with provider prefix.

        If the model name already contains ':', it is used as-is — except a bare
        ``openai:`` prefix, which is rewritten to ``openai-responses:`` so it hits
        the Responses API (tools + reasoning models). Otherwise the prefix from the
        LLM_PROVIDER setting is prepended.

        Examples:
            "gpt-5.5"             → "openai-responses:gpt-5.5"
            "claude-opus-4-7"     → "anthropic:claude-opus-4-7"
            "gemini-2.5-flash"    → "google-gla:gemini-2.5-flash"
            "openai:gpt-5.5"      → "openai-responses:gpt-5.5"  (rewritten)
            "openai-responses:gpt-5.5" → "openai-responses:gpt-5.5"  (unchanged)
        """
        if ":" in self.model_name:
            if self.model_name.startswith("openai:"):
                return f"openai-responses:{self.model_name.removeprefix('openai:')}"
            return self.model_name
        prefix = _PROVIDER_PREFIXES.get(settings.LLM_PROVIDER, settings.LLM_PROVIDER)
        return f"{prefix}:{self.model_name}"

    @property
    def uses_sandbox(self) -> bool:
        """Whether runs work in a sandbox the agent can read uploaded files from."""
        return settings.PYDANTIC_DEEP_BACKEND_TYPE in ("daytona", "floo")

    def _create_workspace(self) -> AbstractCapability[Any]:
        """Create the workspace capability based on PYDANTIC_DEEP_BACKEND_TYPE."""
        if settings.PYDANTIC_DEEP_BACKEND_TYPE == "floo":
            # Needs the `floo-sandbox` package, which the project depends on
            # when generated with the Floo sandbox.
            return FlooWorkspace(sandbox_name=f"pd-{self.conversation_id}")

        if self.uses_sandbox:
            # Needs the `daytona` extra of pydantic-ai-backend, which the project
            # depends on when generated with the Daytona sandbox.
            from pydantic_ai_backends import DaytonaWorkspace

            return DaytonaWorkspace(sandbox_name=f"pd-{self.conversation_id}")

        # Default: in-memory, no cross-connection persistence
        if self._workspace_documents is not None:
            return StateWorkspace(store=self._workspace_documents)
        return StateWorkspace()

    def _get_system_prompt(self) -> str:
        """Return the base system prompt."""
{%- if cookiecutter.enable_rag %}
        return get_system_prompt_with_rag()
{%- else %}
        return DEFAULT_SYSTEM_PROMPT
{%- endif %}

    def _build_agent_and_deps(self) -> tuple[Agent[DeepAgentDeps, str], DeepAgentDeps]:
        """Instantiate the pydantic-deep agent and its dependencies."""
        workspace = self._create_workspace()
{%- if cookiecutter.use_openai_compatible %}
        # A Model instance: the endpoint is a base URL no model string can carry.
        model = build_openai_compatible_model(self.model_name)
        model_str = f"{model.system}:{model.model_name}"
{%- else %}
        model_str = self._get_model_string()
        model = model_str
{%- endif %}
        history_path = (
            self._history_messages_path
            if self._history_messages_path is not None
            else f".pydantic-deep/sessions/{self.conversation_id}/messages.json"
        )

        logger.info(
            "Creating PydanticDeep agent — model=%s workspace=%s conversation=%s",
            model_str,
            type(workspace).__name__,
            self.conversation_id,
        )

{%- if cookiecutter.enable_rag or cookiecutter.enable_charts %}
        extra_tools: list[Any] = []
{%- if cookiecutter.enable_rag %}
        extra_tools.append(PAITool(_rag_search))
{%- endif %}
{%- if cookiecutter.enable_charts %}
        extra_tools.append(PAITool(create_chart_tool))
{%- endif %}
{%- else %}
        extra_tools: list[Any] = []
{%- endif %}

        agent = create_deep_agent(
            model=model,
            workspace=workspace,
            instructions=self._get_system_prompt(),
            # Per-conversation history persistence
            history_messages_path=history_path,
            # Built-in tool groups
            include_filesystem=True,
            include_execute=settings.PYDANTIC_DEEP_INCLUDE_EXECUTE,
            include_todo=True,
            include_subagents=settings.PYDANTIC_DEEP_INCLUDE_SUBAGENTS,
            include_builtin_subagents=settings.PYDANTIC_DEEP_INCLUDE_SUBAGENTS,
            include_skills=settings.PYDANTIC_DEEP_INCLUDE_SKILLS,
            include_plan=settings.PYDANTIC_DEEP_INCLUDE_PLAN,
            # Memory: shared MEMORY.md across all conversations in the workspace
            include_memory=settings.PYDANTIC_DEEP_INCLUDE_MEMORY,
            memory_dir=".pydantic-deep",
            # Context discovery: reads AGENTS.md, SOUL.md from workspace root
            context_discovery=True,
            # Web tools (built-in pydantic-ai WebSearch / WebFetch)
            web_search=settings.PYDANTIC_DEEP_WEB_SEARCH,
            web_fetch=True,
            # Context management: auto-compress history at token budget
            context_manager=True,
            # Cost tracking
            cost_tracking=True,
            # Thinking effort — "auto" lets pydantic-ai resolve per-provider
            thinking=self.thinking_effort or "auto",
            # Extra tools (e.g. RAG search)
            **({"tools": extra_tools} if extra_tools else {}),
        )

        deps = DeepAgentDeps()
        return agent, deps

    async def upload_file(self, filename: str, content: bytes | str) -> str:
        """Make a file available in the workspace of the next run.

        pydantic-deep writes it into the run's workspace when the run starts.

        Args:
            filename: The file's name; it lands under ``uploads/``.
            content: File content (bytes or str).

        Returns:
            The workspace-relative path, e.g. ``uploads/report.pdf``.
        """
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        return await self.deps.upload_file(filename, data)

    @property
    def agent(self) -> Agent:
        """Get or create the underlying pydantic-ai Agent."""
        if self._agent is None:
            self._agent, self._deps = self._build_agent_and_deps()
        return self._agent

    @property
    def deps(self) -> DeepAgentDeps:
        """Get or create the DeepAgentDeps for this assistant."""
        if self._deps is None:
            self._agent, self._deps = self._build_agent_and_deps()
        return self._deps

    async def run(
        self,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        context: PydanticDeepContext | None = None,
    ) -> tuple[str, list[Any], PydanticDeepContext]:
        """Run the agent and return the full response.

        Args:
            user_input: User's message.
            history: The conversation so far, as ``{"role", "content"}`` dicts -
                pydantic-deep keeps none between runs itself.
            context: Optional runtime context (user_id, user_name, metadata).

        Returns:
            Tuple of (output_text, tool_events, context).
        """
        agent_context: PydanticDeepContext = context if context is not None else {}
        logger.info("Running PydanticDeep agent: %s…", user_input[:100])

{%- if cookiecutter.enable_teams and cookiecutter.enable_rag %}
        token = _active_kb_collections.set(agent_context.get("kb_collection_names") or [])
        try:
            result = await self.agent.run(
                user_input, deps=self.deps, message_history=to_model_messages(history)
            )
        finally:
            _active_kb_collections.reset(token)
{%- else %}
        result = await self.agent.run(
                user_input, deps=self.deps, message_history=to_model_messages(history)
            )
{%- endif %}

        tool_events: list[Any] = []
        for message in result.all_messages():
            if hasattr(message, "parts"):
                for part in message.parts:
                    if hasattr(part, "tool_name"):
                        tool_events.append(part)

        logger.info("PydanticDeep run complete. Output: %d chars", len(result.output))
        return result.output, tool_events, agent_context

    async def stream(
        self,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        context: PydanticDeepContext | None = None,
    ):
        """Stream agent execution token by token.

        Args:
            user_input: User's message.
            history: The conversation so far, as ``{"role", "content"}`` dicts -
                pydantic-deep keeps none between runs itself.
            context: Optional runtime context.

        Yields:
            Tuples of ("messages", (chunk, metadata)) for LLM tokens.
        """
        logger.info("Streaming PydanticDeep agent: %s…", user_input[:100])

{%- if cookiecutter.enable_teams and cookiecutter.enable_rag %}
        agent_context: PydanticDeepContext = context if context is not None else {}
        token = _active_kb_collections.set(agent_context.get("kb_collection_names") or [])
        try:
            async with self.agent.run_stream(
                user_input, deps=self.deps, message_history=to_model_messages(history)
            ) as response:
                async for text in response.stream_text(delta=True):
                    yield "messages", (text, {})
        finally:
            _active_kb_collections.reset(token)
{%- else %}
        async with self.agent.run_stream(
                user_input, deps=self.deps, message_history=to_model_messages(history)
            ) as response:
            async for text in response.stream_text(delta=True):
                yield "messages", (text, {})
{%- endif %}


def get_agent(
    model_name: str | None = None,
    thinking_effort: str | None = None,
    conversation_id: str = "default",
    user_id: str | None = None,
    user_name: str | None = None,
    history_messages_path: str | None = None,
    workspace_documents: MutableMapping[str, StateBackend] | None = None,
) -> PydanticDeepAssistant:
    """Create a PydanticDeepAssistant instance.

    Args:
        model_name: Override AI_MODEL from settings.
        thinking_effort: Extended thinking effort level (e.g. "low", "medium", "high").
        conversation_id: Scope history to this conversation (default: "default").
        user_id: Optional user identifier for context.
        user_name: Optional user display name for context.
        history_messages_path: Override the history file path inside the workspace.
        workspace_documents: Store for the in-memory workspace's documents, kept
            by the caller across turns so a conversation's files survive them.
            Useful for project-scoped chats where each chat has its own path.

    Returns:
        Configured PydanticDeepAssistant.
    """
    return PydanticDeepAssistant(
        model_name=model_name,
        thinking_effort=thinking_effort,
        conversation_id=conversation_id,
        user_id=user_id,
        user_name=user_name,
        history_messages_path=history_messages_path,
        workspace_documents=workspace_documents,
    )


async def run_agent(
    user_input: str,
    conversation_id: str = "default",
    context: PydanticDeepContext | None = None,
) -> tuple[str, list[Any], PydanticDeepContext]:
    """One-shot convenience wrapper for running the agent.

    Args:
        user_input: User's message.
        conversation_id: Conversation scope for history.
        context: Optional runtime context.

    Returns:
        Tuple of (output_text, tool_events, context).
    """
    assistant = get_agent(conversation_id=conversation_id)
    return await assistant.run(user_input, context)
{%- else %}
"""PydanticDeep Assistant agent — not configured."""
{%- endif %}
