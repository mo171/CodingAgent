from dotenv import load_dotenv
import os

# Load variables from .env file into the environment
load_dotenv()

# Access environment variables
API_KEY = os.getenv("API_KEY")
BASE_URL = os.getenv("BASE_URL")
MODEL = os.getenv("MODEL")

from dataclasses import dataclass, field
from pathlib import Path

@dataclass
class Config:
    model_name: str | None = MODEL
    cwd: Path = field(default_factory=Path.cwd)
    developer_instructions: str | None = None
    user_instructions: str | None = None
