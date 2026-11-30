"""Application settings, read from the environment.

Nothing secret has a default. A missing key fails at startup rather than at the
first upload, so a misconfigured deployment is obvious immediately.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- core ---------------------------------------------------------------

    database_url: str
    secret_key: str
    debug: bool = False

    #: Host names this deployment answers to, comma-separated. Set it in
    #: production: with it unset any Host header is accepted, which lets a
    #: request for another domain be served by this one and lets absolute
    #: URLs be built from whatever the caller claimed.
    allowed_hosts: str = ""

    @property
    def allowed_host_list(self) -> list[str]:
        hosts = [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]
        return hosts or ["*"]

    # Where uploaded audio is written. Deliberately outside the static
    # directory: audio is served through an authorised endpoint, never by
    # guessing a URL.
    storage_dir: Path = Path("storage")

    # --- speech-to-text backend ---------------------------------------------
    #
    # The endpoint is configuration, not a constant. Keeping it here rather
    # than in code means a deployment can be pointed at a staging endpoint, or
    # at an in-house model, without a release -- and the repository names no
    # particular vendor.

    stt_provider: str = "hosted"
    stt_api_url: str = ""
    stt_api_key: str = ""

    # --- limits -------------------------------------------------------------
    #
    # Transcription is billed per minute upstream, so every limit here is a
    # spend control as much as an abuse control. The defaults are deliberately
    # small; raise them in .env once you know what the traffic looks like.

    #: Free transcriptions a visitor gets before being asked to sign in.
    guest_trial_limit: int = 3

    #: Longest audio a visitor may send without an account, in seconds.
    guest_max_duration_seconds: int = 60

    #: Longest audio a signed-in user may send, in seconds.
    user_max_duration_seconds: int = 600

    #: Largest upload accepted at all, in megabytes.
    max_upload_mb: int = 25

    #: Per-address daily cap, so clearing cookies does not reset the trial.
    ip_daily_job_limit: int = 12

    #: Whole-service daily cap. The last line of defence for the upstream
    #: balance: once reached, new work is refused until the next day.
    global_daily_minutes: int = 120

    # --- accounts -----------------------------------------------------------

    #: Whoever registers with this address becomes an administrator. Set it
    #: before creating the account; it is read at sign-up, not on every
    #: request, so changing it later does not demote anyone.
    admin_email: str = ""

    #: Minutes a new account starts with.
    signup_free_minutes: float = 10.0

    #: Telegram handle, without the @, that users are sent to for more
    #: minutes. Configuration rather than a constant: a personal contact
    #: detail does not belong in a public repository, and whoever runs this
    #: should not have to edit code to put their own there.
    support_telegram: str = ""

    #: Attempts before a job is given up on.
    max_attempts: int = 3

    #: Seconds the worker waits when there is nothing to do.
    worker_idle_seconds: float = 2.0

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
