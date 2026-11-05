from fastapi import APIRouter, status
from .models import (
    DirectoryContents,
    DirectoryContentsRequest,
    FileContent,
    FileContentRequest,
    RepositoryInspectRequest,
    RepositoryMetadata,
)
from .repository_urls import parse_public_github_repository_url
from .tools.repository import get_directory_contents, get_file_content, get_repository_metadata

repository_router = APIRouter(prefix="/api/v1/repositories", tags=["repositories"])


@repository_router.post(
    "/inspect",
    response_model=RepositoryMetadata,
    status_code=status.HTTP_200_OK,
)
async def inspect_repository(request: RepositoryInspectRequest) -> RepositoryMetadata:
    repository = parse_public_github_repository_url(request.repository_url)
    return await get_repository_metadata(repository)


@repository_router.post("/contents", response_model=DirectoryContents)
async def list_directory_contents(request: DirectoryContentsRequest) -> DirectoryContents:
    repository = parse_public_github_repository_url(request.repository_url)
    return await get_directory_contents(repository, request.path)


@repository_router.post("/file", response_model=FileContent)
async def read_file_content(request: FileContentRequest) -> FileContent:
    repository = parse_public_github_repository_url(request.repository_url)
    return await get_file_content(repository, request.path)
