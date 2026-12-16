from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

class Criterion(Strict):
    id: str
    requirement: str
    importance: Literal['required', 'preferred']
    jd_evidence: str

class RoleDraft(Strict):
    """Model output, before resolving each JD reference against the input."""
    title: str
    role_summary: str
    search_terms: list[str]
    related_keywords: list[str]
    criteria: list[Criterion]


class RoleAnalysis(RoleDraft):
    @model_validator(mode='after')
    def validate_rubric(self):
        if not self.title or not self.role_summary:
            raise ValueError('Role title and summary are required')
        if len(self.search_terms) != 3 or len({x.casefold() for x in self.search_terms}) != 3 or not all(self.search_terms):
            raise ValueError('Exactly three distinct search terms are required')
        if not self.criteria or len({c.id for c in self.criteria}) != len(self.criteria):
            raise ValueError('Criteria must be nonempty and have unique IDs')
        if any(not c.id or not c.requirement or not c.jd_evidence for c in self.criteria):
            raise ValueError('Every criterion needs an ID, requirement and JD quote')
        return self

class RoleSettings(Strict):
    title: str = ''
    country: str = 'Japan'
    city: str = 'Tokyo'
    output_language: Literal['English', 'Japanese'] = 'English'
    languages: list[str] = Field(default_factory=lambda: ['English', 'Japanese'])

    @field_validator('languages')
    @classmethod
    def clean_languages(cls, values):
        result = []
        for value in values:
            value = value.strip()
            if value and value.casefold() not in {v.casefold() for v in result}:
                result.append(value)
        return result

class CandidateInput(Strict):
    name: str = Field(min_length=1)
    profile_url: str = ''
    profile_text: str = Field(min_length=1)
    location: str = ''
    current_title: str = ''
    current_company: str = ''
    previous_title: str = ''
    previous_company: str = ''
    email: str = ''

    @field_validator('profile_url')
    @classmethod
    def safe_url(cls, value):
        if not value:
            return ''
        url = HttpUrl(value)
        if url.scheme != 'https' or url.username or url.password:
            raise ValueError('Profile link must be a public HTTPS link')
        return str(url)

    @field_validator('email')
    @classmethod
    def safe_email(cls, value):
        if value and (value.count('@') != 1 or any(c.isspace() or c in '?&#<>;' for c in value)):
            raise ValueError('Provide one known email address or leave it blank')
        return value

class Evidence(Strict):
    criterion_id: str
    status: Literal['strong', 'partial', 'not_stated', 'contradicted']
    quote: str
    explanation: str

class LanguageEvidence(Strict):
    language: str
    status: Literal['stated', 'inferred', 'not_stated']
    quote: str
    proficiency: str

class Position(Strict):
    title: str
    company: str
    dates: str
    quote: str

class ProfileAnalysis(Strict):
    current: Position
    previous: Position
    location: str
    location_status: Literal['match', 'outside', 'unconfirmed']
    location_quote: str
    summary: str
    evidence: list[Evidence]
    languages: list[LanguageEvidence]

class InternalProfileAnalysis(ProfileAnalysis):
    role_evidence: str
    domain_evidence: str

class SearchTerms(Strict):
    terms: list[str]
    @field_validator('terms')
    @classmethod
    def three_terms(cls, values):
        if len(values) != 3 or any(not x.strip() for x in values) or len({x.strip().casefold() for x in values}) != 3:
            raise ValueError('Enter three distinct search terms')
        return [x.strip() for x in values]
