from pydantic_settings import BaseSettings, SettingsConfigDict
from dotenv import find_dotenv


class Settings(BaseSettings):
    database_url: str
    jwt_secret_key: str
    gemini_api_key: str
    gemini_model: str = "gemini-2.5-flash"
    google_client_id: str
    access_token_expire_minutes: int = 30
    # Where the Flutter app is served; invite links point here (APP_URL in .env).
    app_url: str = "http://localhost:8080"
    # Beta study (study/upload.py). Empty = nothing is ever sent.
    participant_code: str = ""      # e.g. P07, set per tester package
    study_url: str = ""             # the Google Apps Script web app URL
    study_token: str = ""           # shared secret the script checks

    model_config = SettingsConfigDict(env_file=find_dotenv())
settings = Settings()