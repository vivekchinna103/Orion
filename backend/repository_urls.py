from dataclasses import dataclass
from urllib.parse import urlparse

from .errors import AppError


@dataclass(frozen=True)
class ParsedRepositoryUrl:
    owner: str
    repository: str

    @property
    def normalized_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repository}"


def parse_public_github_repository_url(value: str) -> ParsedRepositoryUrl:
    try:
        parsed = urlparse(value.strip())
    except ValueError as error:
        raise AppError("repository_url is not a valid URL.", status_code=422) from error

    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        raise AppError(
            status_code=422,
            detail="repository_url must be an HTTPS GitHub repository URL.",
        )

    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) != 2 or parsed.params or parsed.query or parsed.fragment:
        raise AppError(
            status_code=422,
            detail="repository_url must have the form https://github.com/{owner}/{repository}.",
        )

    owner, repository = path_parts
    if repository.endswith(".git"):
        repository = repository.removesuffix(".git")

    if not owner or not repository:
        raise AppError(
            status_code=422,
            detail="repository_url must include an owner and repository name.",
        )

    return ParsedRepositoryUrl(owner=owner, repository=repository)
