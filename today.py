"""Updates dark_mode.svg and light_mode.svg with live GitHub stats for S3I7."""
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

USER_NAME = os.environ.get("USER_NAME", "S3I7")
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "").strip()
GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

SVG_FILES = [Path("dark_mode.svg"), Path("light_mode.svg")]


def headers() -> dict:
    h = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{USER_NAME}-profile-stats",
    }
    if ACCESS_TOKEN:
        h["Authorization"] = f"Bearer {ACCESS_TOKEN}"
    return h


def graphql(query: str, variables: dict) -> dict:
    resp = requests.post(
        GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers=headers(),
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    if "errors" in payload:
        raise RuntimeError(f"GraphQL error: {payload['errors']}")
    return payload["data"]


def fetch_overview(login: str) -> dict:
    query = """
    query($login: String!, $cursor: String) {
      user(login: $login) {
        followers { totalCount }
        repositoriesContributedTo(
          first: 100
          includeUserRepositories: false
          contributionTypes: [COMMIT, PULL_REQUEST, ISSUE]
        ) { totalCount }
        repositories(
          first: 100
          after: $cursor
          ownerAffiliations: OWNER
          isFork: false
        ) {
          totalCount
          pageInfo { hasNextPage endCursor }
          nodes {
            name
            nameWithOwner
            isPrivate
            stargazerCount
            defaultBranchRef {
              target {
                ... on Commit {
                  history(first: 1) { totalCount }
                }
              }
            }
          }
        }
      }
    }
    """
    repos = []
    cursor = None
    followers = 0
    contrib = 0
    total_repos = 0

    while True:
        data = graphql(query, {"login": login, "cursor": cursor})["user"]
        followers = data["followers"]["totalCount"]
        contrib = data["repositoriesContributedTo"]["totalCount"]
        repo_conn = data["repositories"]
        total_repos = repo_conn["totalCount"]
        repos.extend(repo_conn["nodes"])
        if not repo_conn["pageInfo"]["hasNextPage"]:
            break
        cursor = repo_conn["pageInfo"]["endCursor"]

    stars = sum(r["stargazerCount"] for r in repos)
    commits = 0
    for r in repos:
        ref = r.get("defaultBranchRef")
        if ref and ref.get("target"):
            commits += ref["target"]["history"]["totalCount"]

    return {
        "repos": total_repos,
        "contrib": contrib,
        "stars": stars,
        "commits": commits,
        "followers": followers,
        "repo_nodes": repos,
    }


def fetch_loc(login: str, repo_nodes: list[dict], max_retries: int = 4) -> tuple[int, int] | None:
    """Sums authored line additions and deletions across owned non-empty repos.

    Returns None if GitHub is still computing stats for every repo after retries,
    so callers preserve the previous SVG numbers instead of wiping them to zero.
    """
    total_add = 0
    total_del = 0
    fetched_any = False

    for node in repo_nodes:
        if not node.get("defaultBranchRef"):
            continue
        url = f"{REST_URL}/repos/{node['nameWithOwner']}/stats/contributors"
        data = None
        for attempt in range(max_retries):
            resp = requests.get(url, headers=headers(), timeout=30)
            if resp.status_code == 200:
                data = resp.json()
                break
            if resp.status_code == 202:
                time.sleep(2 + attempt * 2)
                continue
            if resp.status_code == 204:
                data = []
                break
            break

        if not isinstance(data, list):
            continue
        fetched_any = True
        for entry in data:
            author = entry.get("author") or {}
            if author.get("login", "").lower() == login.lower():
                for week in entry.get("weeks", []):
                    total_add += int(week.get("a", 0))
                    total_del += int(week.get("d", 0))

    return (total_add, total_del) if fetched_any else None


def fmt(n: int) -> str:
    return f"{n:,}"


def dots(length: int) -> str:
    return "." * max(2, length) + " "


def update_svg(path: Path, stats: dict) -> bool:
    tree = ET.parse(path)
    root = tree.getroot()
    by_id = {el.attrib["id"]: el for el in root.iter() if "id" in el.attrib}

    def set_text(el_id: str, value: str) -> None:
        if el_id in by_id:
            by_id[el_id].text = value

    repos_str = fmt(stats["repos"])
    contrib_str = fmt(stats["contrib"])
    stars_str = fmt(stats["stars"])
    commits_str = fmt(stats["commits"])
    followers_str = fmt(stats["followers"])

    repos_left_len = len(f"Repos: .. {repos_str} (Contrib: {contrib_str}) | Stars: ")
    set_text("repos_val", repos_str)
    set_text("contrib_val", f" (Contrib: {contrib_str})")
    set_text("stars_val", stars_str)
    set_text("stars_dots", dots(50 - repos_left_len - len(stars_str) - 1))

    commits_left_len = len("Commits: ") + len(commits_str) + len(" | Followers: ") + len(followers_str)
    total_cf_dots = max(4, 50 - commits_left_len - 2)
    c_dots_len = (total_cf_dots * 2) // 3
    f_dots_len = max(2, total_cf_dots - c_dots_len)
    set_text("commits_val", commits_str)
    set_text("commits_dots", "." * c_dots_len + " ")
    set_text("followers_val", followers_str)
    set_text("followers_dots", "." * f_dots_len + " ")

    if stats.get("loc_add") is not None and stats.get("loc_del") is not None:
        add_n = stats["loc_add"]
        del_n = stats["loc_del"]
        net_n = add_n - del_n
        set_text("loc_net", fmt(net_n))
        set_text("loc_add", f"{fmt(add_n)}++")
        set_text("loc_del", f"{fmt(del_n)}--")

    original = path.read_text(encoding="utf-8")
    tree.write(path, encoding="utf-8", xml_declaration=False)
    updated = path.read_text(encoding="utf-8")
    # Preserve clean trailing newline
    if not updated.endswith("\n"):
        updated += "\n"
        path.write_text(updated, encoding="utf-8")
    return updated != original


def main() -> int:
    if not ACCESS_TOKEN:
        print("Error: ACCESS_TOKEN environment variable is required.", file=sys.stderr)
        return 1

    print(f"Fetching GitHub stats for {USER_NAME}...")
    overview = fetch_overview(USER_NAME)
    loc = fetch_loc(USER_NAME, overview.pop("repo_nodes"))
    if loc is not None:
        overview["loc_add"], overview["loc_del"] = loc
        print(
            f"Stats: repos={overview['repos']}, contrib={overview['contrib']}, "
            f"stars={overview['stars']}, commits={overview['commits']}, "
            f"followers={overview['followers']}, loc=+{loc[0]}/-{loc[1]}"
        )
    else:
        print("Warning: LOC stats unavailable (HTTP 202/rate limit); keeping existing LOC values.")

    if "--dry-run" in sys.argv:
        print("Dry run complete; no SVGs modified.")
        return 0

    changed = False
    for svg_path in SVG_FILES:
        if svg_path.exists():
            if update_svg(svg_path, overview):
                print(f"Updated {svg_path}")
                changed = True
            else:
                print(f"No changes in {svg_path}")
    if not changed:
        print("SVGs already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
