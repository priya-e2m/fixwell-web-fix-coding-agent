from pydantic import BaseModel, Field


class TicketCreate(BaseModel):
    title: str = Field(min_length=3, max_length=240)
    description: str = Field(min_length=8, max_length=12000)
    repository_id: int = Field(gt=0)


class ReplyCreate(BaseModel):
    answer: str = Field(min_length=1, max_length=5000)


class SignupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=200)


class LoginCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=200)


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class RepositoryUpdate(BaseModel):
    default_branch: str = Field(min_length=1, max_length=240)
    build_command: str = Field(min_length=1, max_length=500)
    test_command: str = Field(min_length=1, max_length=500)


class RepositoryAdd(BaseModel):
    github_url: str = Field(min_length=1, max_length=1000)


class AgentPreferencesUpdate(BaseModel):
    max_fix_attempts: int = Field(ge=1, le=3)
    requests_per_minute: int = Field(ge=40, le=300)
    session_days: int = Field(ge=1, le=30)
