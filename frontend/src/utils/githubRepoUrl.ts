/** Returns whether the value is a GitHub repository URL or clone URL. */
export function isValidGitHubRepoUrl(value: unknown): value is string {
	if (typeof value !== "string" || value.trim().length === 0) {
		return false;
	}
	const trimmedValue = value.trim();

	let url: URL;

	try {
		url = new URL(trimmedValue);
	} catch {
		return false;
	}

	const authority = trimmedValue.match(/^https:\/\/([^/?#]*)/i)?.[1];
	if (
		url.protocol !== "https:" ||
		url.hostname.toLowerCase() !== "github.com" ||
		authority?.toLowerCase() !== "github.com" ||
		url.username !== "" ||
		url.password !== "" ||
		url.port !== "" ||
		trimmedValue.includes("?") ||
		trimmedValue.includes("#")
	) {
		return false;
	}

	const parts = url.pathname.split("/").filter(Boolean);
	return parts.length === 2 && parts[1] !== ".git";
}
