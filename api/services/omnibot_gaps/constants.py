"""Shared constants for the OmniBot gap modules.

No provider key, token, password or secret appears in this file or anywhere
in this package. Keys are read from environment variables only, at call time.
"""

# Contract section 11: India rate Rs 2.02 per minute before GST, until
# Phase 3 measures the German rate. The German credit rate stays OPEN.
COST_PER_MINUTE_INR = 2.02

# Contract section 3: voice clone sample rules.
VOICE_SAMPLE_EXTENSIONS = {".wav", ".mp3", ".m4a"}
VOICE_SAMPLE_MAX_BYTES = 50 * 1024 * 1024
VOICE_SAMPLE_MAX_SECONDS = 600
VOICE_SAMPLE_RECOMMENDED_MIN_SECONDS = 180
VOICE_SAMPLE_RECOMMENDED_MAX_SECONDS = 300

# Contract section 3: languages.
CONTRACT_LANGUAGES = {"hi", "en", "gu", "de"}
VOICE_PROVIDERS = {"sarvam", "elevenlabs"}

# Contract section 7: retention bounds.
RETENTION_MIN_VALUE = 1
RETENTION_MAX_DAYS = 365
RETENTION_MAX_CALLS = 100000
RETENTION_DEFAULT_TYPE = "days"
RETENTION_DEFAULT_VALUE = 30

# Contract section 3: voice test preview expiry, seconds.
VOICE_TEST_PREVIEW_EXPIRY_SECONDS = 900

# Contract section 1: recording playback expiry, seconds.
RECORDING_URL_EXPIRY_SECONDS = 900
