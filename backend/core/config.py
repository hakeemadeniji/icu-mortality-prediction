"""
ICU-MP 2.0 configuration.

Every setting can be overridden by an environment variable of the same name (or the
git-ignored backend/icump.env). Integration settings carry the interface ID (IF-xx) they
configure, matching the interface catalogue in docs/architecture/index.html.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(BACKEND_DIR / "icump.env"), extra="ignore",
                                      case_sensitive=True)

    # --- Service ---------------------------------------------------------
    APP_NAME: str = "ICU-MP"
    HOST: str = "127.0.0.1"
    PORT: int = 8054
    PUBLIC_BASE_URL: str = "http://localhost:8054"       # how the EHR reaches this service
    APP_BASE_URL: str = "http://localhost:8054"          # clinician web app (served by this service)
    ALLOWED_ORIGINS: List[str] = ["http://localhost:3054"]  # only the Vite dev server needs CORS
    WEB_DIST: str = str(BACKEND_DIR.parent / "frontend" / "dist")  # built web app; served if present
    # Who may frame the web app: the EHR origin(s) when it runs embedded as a SMART app
    FRAME_ANCESTORS: str = "'self'"
    LOG_LEVEL: str = "INFO"
    DEMO_MODE: bool = True   # seed synthetic ICU patients at startup (never in production)

    # --- Storage -----------------------------------------------------------
    # SQLite for a single node / development; PostgreSQL in production, e.g.
    # postgresql+psycopg://icump:***@db:5432/icump
    DATABASE_URL: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'icump.db').as_posix()}"
    OBSERVATION_RETENTION_HOURS: int = 72

    # --- Model registry ------------------------------------------------------
    MODEL_PATH: str = str(BACKEND_DIR / "model_registry" / "icu-mp-mortality.json")
    MODEL_SHA256: str = ""            # pin a validated artifact; startup fails on mismatch
    CHALLENGER_MODEL_PATH: str = ""   # optional; scored in shadow mode, never shown

    # --- Scoring windows -----------------------------------------------------
    VITALS_STALE_HOURS: float = 4.0   # older vitals are ignored for real-time scores
    LABS_WINDOW_HOURS: float = 24.0   # worst lab value in this window (SOFA / APACHE II)

    # --- Alert policy (set thresholds during the silent period) ------------
    ALERT_MORTALITY_WATCH: float = 0.15
    ALERT_MORTALITY_URGENT: float = 0.30
    ALERT_MORTALITY_EMERGENCY: float = 0.50
    ALERT_SUPPRESS_MINUTES: int = 60        # same-tier re-alert suppression
    ALERT_RESOLVE_AFTER: int = 2            # consecutive lower-tier assessments to resolve
    ALERT_ESCALATE_MINUTES: int = 2         # unacknowledged -> next escalation level
    ALERT_MAX_ESCALATION: int = 2           # 0 nurse, 1 charge nurse, 2 rapid-response team
    # "No alert" needs at least this many of the 5 core vital signs (heart rate, respiratory rate,
    # blood pressure, SpO2, temperature) to be current; otherwise the patient shows "Not assessed".
    ALERT_MIN_CURRENT_VITALS: int = 3
    ALERTS_VISIBLE: bool = True             # False = silent period: score and log, show nothing

    # --- Security -------------------------------------------------------------
    # AUTH_MODE=dev accepts unauthenticated calls (local only). AUTH_MODE=oidc requires
    # a bearer token from the hospital IdP / EHR SMART server, verified against its JWKS.
    AUTH_MODE: str = "dev"
    OIDC_ISSUER: str = ""
    OIDC_AUDIENCE: str = ""
    # CDS Hooks clients (EHRs) allowed to call /cds-services: {issuer: jwks_url}  (IF-08)
    CDS_TRUSTED_ISSUERS: Dict[str, str] = {}

    # --- IF-05 FHIR Subscription receiver -----------------------------------
    SUBSCRIPTION_SECRET: str = "change-me"  # sent by the EHR in the channel header
    SUBSCRIPTION_TOPIC_URL: str = "http://hl7.org/SubscriptionTopic/observation-create"

    # --- IF-06 / IF-07 EHR FHIR API (SMART Backend Services) ---------------
    FHIR_BASE_URL: str = ""            # e.g. https://ehr.example.org/fhir/R4 ; empty = no write-back
    FHIR_CLIENT_ID: str = ""
    FHIR_PRIVATE_KEY_PATH: str = ""    # RS384 private key (PEM); public half served at /.well-known/jwks.json
    FHIR_KEY_ID: str = "icu-mp-1"
    FHIR_SCOPES: str = ("system/Patient.rs system/Encounter.rs system/Observation.rs system/Condition.rs "
                        "system/MedicationAdministration.rs system/Procedure.rs system/RiskAssessment.c "
                        "system/Observation.c system/Flag.c system/Task.c system/Provenance.c")
    FHIR_WRITE_BACK: bool = False
    # write back only when the result changes (tier, NEWS2, mortality by >= 2 points) or hourly,
    # so a minute-by-minute device feed does not flood the chart
    WRITEBACK_HEARTBEAT_MINUTES: int = 60

    # --- IF-09 SMART App Launch (clinician-facing app, public client + PKCE) --
    SMART_CLIENT_ID: str = "icu-mp-web"   # as registered with the EHR
    SMART_SCOPES: str = ("launch openid fhirUser patient/Patient.rs patient/Encounter.rs patient/Observation.rs "
                         "patient/Condition.rs patient/MedicationAdministration.rs")

    # --- IF-04 HL7 v2 over MLLP -------------------------------------------------
    HL7_MLLP_PORT: int = 0             # 0 = listener off; e.g. 2575
    HL7_TLS_CERT: str = ""
    HL7_TLS_KEY: str = ""
    HL7_ICU_UNITS: List[str] = ["MICU", "SICU", "CCU", "NICU-ADULT", "ICU"]
    HL7_SENDING_APP: str = "ICU-MP"
    HL7_SENDING_FACILITY: str = "HOSPITAL"

    # --- IF-10 alarm communication manager (via interface engine) ----------
    ACM_OUTBOUND_DIR: str = str(BACKEND_DIR / "data" / "outbound" / "pcd04")  # file drop if no MLLP target
    ACM_MLLP_HOST: str = ""
    ACM_MLLP_PORT: int = 0

    # --- Audit (IF-12) ---------------------------------------------------------
    AUDIT_SYSLOG_HOST: str = ""        # optional SIEM forwarding target

    def deployment_problems(self) -> List[str]:
        """Settings that are acceptable on a developer laptop and never in a hospital.

        Checked at startup whenever AUTH_MODE is not "dev"; any problem stops the service.
        """
        if self.AUTH_MODE == "dev":
            return []
        out = []
        if self.AUTH_MODE != "oidc":
            out.append(f"AUTH_MODE must be 'dev' or 'oidc', not {self.AUTH_MODE!r}")
        if not self.OIDC_ISSUER:
            out.append("OIDC_ISSUER is empty: there is no identity provider to verify users against")
        if self.DEMO_MODE:
            out.append("DEMO_MODE is on: synthetic patients would be mixed with real ones")
        if self.SUBSCRIPTION_SECRET == "change-me" or len(self.SUBSCRIPTION_SECRET) < 16:
            out.append("SUBSCRIPTION_SECRET is the default or shorter than 16 characters")
        if not self.MODEL_SHA256:
            out.append("MODEL_SHA256 is empty: the validated model artifact must be pinned")
        return out

    @property
    def data_dir(self) -> Path:
        p = BACKEND_DIR / "data"
        p.mkdir(parents=True, exist_ok=True)
        return p


settings = Settings()
