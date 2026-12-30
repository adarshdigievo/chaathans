from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Content = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64000)]
LocalPath = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
Initiative = Literal["no", "medium", "high"]
MAX_BACKGROUND_TURNS = 100
PermissionMode = Literal["auto", "ask", "full"]
DEFAULT_PROJECT_ROLE = "Contributor"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GitHubDraftFeedback(Input):
    comment: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]


class RegistrySignIn(Input):
    method_id: Short


class SuggestionSource(Input):
    kind: Literal["chat", "project", "run", "watch"]
    id: Short
    title: Short | None = None


class SuggestionCreate(Input):
    dedupe_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    kind: Literal["task", "watch", "research", "extension"]
    title: Short
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    project_id: Short | None = None
    chat_id: Short | None = None
    sources: list[SuggestionSource] = Field(default_factory=list, max_length=8)


class SuggestionDismiss(Input):
    feedback: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1200)] | None = None


class ReviewLoop(Input):
    enabled: bool = Field(strict=True)
    limit: int = Field(default=3, ge=1, le=10, strict=True)


class ReviewerProfile(Input):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    provider: Short
    model: Short | None = None
    effort: Short | None = None
    automatic: bool = False


def unique_reviewers(items):
    if len({p.name.casefold() for p in items}) != len(items):
        raise ValueError("Each reviewer needs a distinct name.")
    return items


ReviewerProfiles = Annotated[list[ReviewerProfile], Field(max_length=8), AfterValidator(unique_reviewers)]


class ProjectCreate(Input):
    path: LocalPath
    name: Short | None = None
    mode: Literal["open", "init", "clone"] = "open"
    source: LocalPath | None = None
    role: Short = DEFAULT_PROJECT_ROLE


class OpenFolders(Input):
    paths: list[LocalPath] = Field(min_length=1, max_length=128)
    role: Short = DEFAULT_PROJECT_ROLE


class SourceCheckout(Input):
    path: LocalPath
    mode: Literal["open", "clone"] = "open"


class ProjectEdit(Input):
    chat_worktrees: bool = Field(default=True, strict=True)
    review_loop: ReviewLoop | None = None
    local_experiments: Literal["inherit", "on", "off"] = "inherit"
    github_role_watch: bool = Field(default=True, strict=True)
    sidebar_hidden: bool = Field(default=False, strict=True)
    sidebar_pinned: bool = Field(default=False, strict=True)
    top_pinned: bool = Field(default=False, strict=True)
    personality: str | None = Field(default=None, max_length=4000)
    file_edits: Literal["native", "review"] | None = None
    reviewer_profiles: ReviewerProfiles | None = None
    reviewer_provider: str | None = Field(default=None, max_length=240)
    reviewer_model: str | None = Field(default=None, max_length=240)
    reviewer_effort: str | None = Field(default=None, max_length=240)
    name: Short | None = None
    role: Short | None = None
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None


class RegistryMode(Input):
    # ACP ids and values are opaque, including any whitespace.
    config_id: str = Field(min_length=1)
    value: str = Field(min_length=1)


class ChatCreate(Input):
    native_options: dict[Short, Short] | None = Field(default=None, max_length=64)
    registry_mode: RegistryMode | None = None
    permission_mode: PermissionMode = "auto"
    permission_provider: Short | None = None
    project_id: Short | None = None
    title: Short = "New chat"
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None


class ProjectPermissionCheck(Input):
    permission_mode: PermissionMode
    provider: Short


class SelectionNames(Input):
    model: Short | None = None
    effort: Short | None = None


class ChatEdit(Input):
    native_options: dict[Short, Short] | None = Field(default=None, max_length=64)
    registry_mode: RegistryMode | None = None
    selection_names: SelectionNames | None = None
    permission_mode: PermissionMode | None = None
    permission_provider: Short | None = None
    sidebar_pinned: bool = Field(default=False, strict=True)
    top_pinned: bool = Field(default=False, strict=True)
    title: Short | None = None
    project_id: Short | None = None
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None
    archived: bool | None = None


class ReviewCreate(Input):
    profile: Short | None = None
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None


class ExperimentRoutineChoice(Input):
    decision: Literal["always", "once", "mute", "undo"]


class ExperimentFeedback(Input):
    decision: Literal["useful", "skip"]


class ProjectFilesDecision(Input):
    decision: Literal["approve", "reject"]
    approval_ids: list[Short] = Field(min_length=1, max_length=3200)


class MessageCreate(Input):
    registry_mode: RegistryMode | None = None
    native_command: str | None = Field(default=None, max_length=130)
    permission_mode: PermissionMode | None = None
    attachment_ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]] = Field(default_factory=list, max_length=8)
    context_chat_ids: list[Short] = Field(default_factory=list, max_length=8)
    content: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64000)] = ""
    mode: Literal["send", "steer", "queue"] = "send"
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None

    @model_validator(mode="after")
    def require_message_or_files(self):
        if not self.content and not self.attachment_ids:
            raise ValueError("Write a message or attach a file.")
        return self


class ProjectCheck(Input):
    image: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    argv: list[Short] = Field(min_length=1, max_length=24)
    output: Literal["text", "image"] = "text"


class NotebookTarget(Input):
    extension_id: Short
    page_id: Short


class WatchCreate(Input):
    web_research: bool | None = Field(default=None, strict=True)
    notebook_target: NotebookTarget | None = None
    project_check: ProjectCheck | None = None
    research_focus: str | None = Field(default=None, max_length=1200)
    inbox_mode: Literal["mentions", "maintainer", "contributor", "assigned"] = "mentions"
    backfill_days: int = Field(default=0, ge=0, le=7)
    project_id: Short | None = None
    chat_id: Short | None = None
    kind: Literal["local", "github_release", "github_notifications", "schedule"] = "local"
    cron: Short | None = None
    timezone: Short = "UTC"
    prompt: Content | None = None
    organization: Short | None = Field(
        default=None, pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$"
    )
    repository: Short | None = None
    asset_name: Short | None = None
    path: LocalPath | None = None
    name: Short | None = None
    sample_path: LocalPath | None = None
    interval_seconds: int = Field(default=300, ge=5, le=2678400)

    @model_validator(mode="after")
    def research_requires_schedule(self):
        if self.web_research is not None and self.kind != "schedule":
            raise ValueError("Web research is available on scheduled instructions.")
        return self


class WatchEdit(Input):
    web_research: bool | None = Field(default=None, strict=True)
    notebook_target: NotebookTarget | None = None
    name: Short | None = None
    enabled: bool | None = None
    interval_seconds: int | None = Field(default=None, ge=5, le=2678400)
    prompt: Content | None = None
    cron: Short | None = None
    timezone: Short | None = None


class Palette(Input):
    name: Short
    mode: Literal["light", "dark"]
    background: str = Field(pattern=r"^#[a-fA-F0-9]{6}$")
    accent: str = Field(pattern=r"^#[a-fA-F0-9]{6}$")


FontFamily = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100, pattern=r"^[^\x00-\x1f\x7f]*$")]


class Typography(Input):
    ui_font: FontFamily = ""
    chat_font: FontFamily = ""
    code_font: FontFamily = ""
    ui_size: int = Field(default=13, ge=12, le=20)
    chat_size: int = Field(default=14, ge=12, le=28)
    code_size: int = Field(default=12, ge=10, le=24)


class ProviderAvailability(Input):
    enabled: bool


class AutoArchive(Input):
    inactive: bool = Field(default=False, strict=True)
    inactive_days: int = Field(default=14, strict=True, ge=1, le=3650)
    merged: bool = Field(default=False, strict=True)
    merged_days: int = Field(default=14, strict=True, ge=1, le=3650)


class Preferences(Input):
    auto_archive: AutoArchive = Field(default_factory=AutoArchive)
    review_loop: ReviewLoop | None = None
    chat_image_previews: bool | None = None
    dynamic_chat_ui: bool = Field(default=False, strict=True)
    appshot_read_text: bool | None = None
    browser_profile: Literal["private", "saved"] | None = None
    suggest_rules: bool | None = None
    auto_save_preferences: bool | None = None
    morning_digest_enabled: bool = False
    next_prompt_suggestions: bool = True
    auto_suggestions: bool = True
    research_releases: bool = True
    suggestion_project_ids: list[Short] = Field(default_factory=list, max_length=200)
    desktop_notifications: bool | None = None
    notification_sounds: Literal["off", "input", "completion", "both"] = "off"
    personality: str | None = Field(default=None, max_length=4000)
    file_edits: Literal["native", "review"] | None = None
    projects_group: Literal["none", "role"] | None = None
    chats_group: Literal["none", "origin", "date"] | None = None
    projects_sort: Literal["recent", "oldest", "name"] | None = None
    chats_sort: Literal["recent", "oldest", "name"] | None = None
    reviewer_profiles: ReviewerProfiles | None = None
    use_expiring_allowance: bool | None = None
    reviewer_provider: str | None = Field(default=None, max_length=240)
    reviewer_model: str | None = Field(default=None, max_length=240)
    reviewer_effort: str | None = Field(default=None, max_length=240)
    background_concurrency: int = Field(default=MAX_BACKGROUND_TURNS, ge=1, le=MAX_BACKGROUND_TURNS)
    unlimited_concurrent_experiments: bool = Field(default=False, strict=True)
    background_daily_limit: int | None = Field(default=None, ge=0, le=1000)
    theme: Literal["system", "light", "dark", "custom"] | None = None
    color_palette: Literal["classic", "slate", "iris", "tide"] = "classic"
    interface_density: Literal["full", "compact"] = "full"
    show_top_tabs: bool = True
    sidebar_recent_chats: bool = Field(default=False, strict=True)
    sidebar_chats_first: bool = Field(default=False, strict=True)
    sidebar_chat_page_size: int | None = Field(default=None, strict=True, gt=0, le=2**53 - 1)
    sidebar_width: int | None = Field(default=None, strict=True, ge=192, le=480)
    inspector_width: int | None = Field(default=None, strict=True, ge=320, le=840)
    typography: Typography = Field(default_factory=Typography)
    onboarding_step: Literal["agents", "initiative", "appearance", "history", "done"] = "agents"
    onboarding_project_id: Short | None = None
    onboarding_dismissed: bool = False
    custom_theme: Palette | None = None
    ide_pinned: bool | None = None
    keep_awake: bool | None = None
    availability: Literal["available", "sleeping"] | None = None
    availability_until: Short | None = None
    evening_reminder_enabled: bool = False
    evening_reminder_time: str = Field(default="20:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    evening_reminder_timezone: Short = "UTC"
    initiative: Initiative | None = None
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None
    editor: Annotated[str, StringConstraints(pattern=r"^(?:code|cursor|zed|pycharm|ide-[a-z0-9-]{1,48}-[0-9a-f]{16})$")] | None = None


def memory_workflow(value):
    return "independent_review" if value == "review" else value


def validate_pr_fix_scope(enabled, workflows):
    if enabled and "pull_request" not in workflows:
        raise ValueError("Choose the pull request workflow to prepare local fixes.")


MemoryWorkflow = Annotated[
    Literal["proactive", "experiment", "pull_request", "scheduled", "independent_review", "interactive"],
    BeforeValidator(memory_workflow),
]
MemoryCondition = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class MemoryCreate(Input):
    content: Content
    project_id: Short | None = None
    chat_id: Short | None = None
    source: Short = "Saved by you"
    kind: Literal["rule", "note", "preference"] = "rule"
    condition: MemoryCondition = ""
    workflows: list[MemoryWorkflow] = Field(default_factory=list, max_length=6)
    keywords: list[Short] = Field(default_factory=list, max_length=32)
    skills: list[Short] = Field(default_factory=list, max_length=32)
    prepare_pr_fixes: bool = False

    @model_validator(mode="after")
    def check_policy(self):
        validate_pr_fix_scope(self.prepare_pr_fixes, self.workflows)
        return self


class MemoryEdit(Input):
    content: Content | None = None
    active: bool | None = None
    kind: Literal["rule", "note", "preference"] | None = None
    condition: MemoryCondition | None = None
    workflows: list[MemoryWorkflow] | None = Field(default=None, max_length=6)
    keywords: list[Short] | None = Field(default=None, max_length=32)
    skills: list[Short] | None = Field(default=None, max_length=32)
    prepare_pr_fixes: bool | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class ExtensionCreate(Input):
    scope: Literal["global", "project"] | None = None
    kind: Literal["kanban", "skill", "mcp", "plugin", "view", "style"]
    config: dict | None = None
    name: Short
    project_id: Short | None = None
    description: Short | None = None
    instructions: Content | None = None
    enabled: bool = True


class ExtensionEdit(Input):
    unattended_tools: list[Short] | None = Field(default=None, max_length=128)
    name: Short | None = None
    enabled: bool | None = None
    instructions: Content | None = None


class ExtensionImport(Input):
    scan_skills: bool = False
    path: LocalPath
    project_id: Short | None = None
    preview: bool = True
