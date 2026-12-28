//! Workspace-row metadata for the sidebar: git branch, folder, pull request.
//! Mirrors `Sources/Sidebar` and `SidebarPathFormatter`.

use std::path::{Path, PathBuf};

/// Finds the git branch for a directory by reading `.git/HEAD` up the tree.
/// Handles worktrees (`.git` file) and detached HEADs (short sha).
pub fn git_branch(dir: &Path) -> Option<String> {
    let (_, git_dir) = git_root(dir)?;
    let head = std::fs::read_to_string(git_dir.join("HEAD")).ok()?;
    let head = head.trim();
    if let Some(r) = head.strip_prefix("ref: ") {
        return Some(r.strip_prefix("refs/heads/").unwrap_or(r).to_string());
    }
    if head.len() >= 7 && head.chars().all(|c| c.is_ascii_hexdigit()) {
        return Some(head[..7].to_string());
    }
    None
}

/// Returns (worktree root, git dir) for the repository containing `dir`.
pub fn git_root(dir: &Path) -> Option<(PathBuf, PathBuf)> {
    let mut cur = Some(dir);
    while let Some(d) = cur {
        let dot = d.join(".git");
        if dot.is_dir() {
            return Some((d.to_path_buf(), dot));
        }
        if dot.is_file() {
            let txt = std::fs::read_to_string(&dot).ok()?;
            let p = txt.trim().strip_prefix("gitdir:")?.trim();
            let p = if Path::new(p).is_absolute() { PathBuf::from(p) } else { d.join(p) };
            return Some((d.to_path_buf(), p));
        }
        cur = d.parent();
    }
    None
}

/// `/home/me/src/x` -> `~/src/x` (SidebarPathFormatter.shortenedPath).
pub fn shorten_path(path: &str, home: &str) -> String {
    let t = path.trim();
    if t.is_empty() || home.is_empty() {
        return t.to_string();
    }
    if t == home {
        return "~".into();
    }
    match t.strip_prefix(home).filter(|r| r.starts_with('/')) {
        Some(rest) => format!("~{rest}"),
        None => t.to_string(),
    }
}

/// What the poller learned about one terminal.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct TermInfo {
    pub cwd: Option<String>,
    pub branch: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PullRequest {
    pub number: u64,
    pub state: String,
    pub url: String,
}

/// Sidebar metadata for one workspace.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct WorkspaceMeta {
    /// The distinct git branches of the panes, first pane first.
    pub branches: Vec<String>,
    pub pull_requests: Vec<PullRequest>,
    /// The folder a file manager would open.
    pub folder: Option<String>,
}

/// The branches to list in a row, each once.
pub fn branches(terms: &[TermInfo]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for b in terms.iter().filter_map(|t| t.branch.as_ref()) {
        if !out.contains(b) {
            out.push(b.clone());
        }
    }
    out
}

/// Parses `gh pr view --json number,state,url` output.
pub fn parse_gh_pr(json: &str) -> Option<PullRequest> {
    let v: serde_json::Value = serde_json::from_str(json).ok()?;
    Some(PullRequest {
        number: v.get("number")?.as_u64()?,
        state: v.get("state")?.as_str()?.to_lowercase(),
        url: v.get("url")?.as_str()?.to_string(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shortens_paths_like_the_mac() {
        assert_eq!(shorten_path("/home/me", "/home/me"), "~");
        assert_eq!(shorten_path("/home/me/src/x", "/home/me"), "~/src/x");
        assert_eq!(shorten_path("/home/meow", "/home/me"), "/home/meow");
    }

    #[test]
    fn reads_branches_including_worktrees_and_detached() {
        let root = std::env::temp_dir().join(format!("cldux-git-{}", std::process::id()));
        let repo = root.join("repo");
        std::fs::create_dir_all(repo.join(".git")).unwrap();
        std::fs::create_dir_all(repo.join("sub/dir")).unwrap();
        std::fs::write(repo.join(".git/HEAD"), "ref: refs/heads/feature/x\n").unwrap();
        assert_eq!(git_branch(&repo.join("sub/dir")).as_deref(), Some("feature/x"));
        let wt = root.join("wt");
        let wt_git = root.join("gitdirs/wt");
        std::fs::create_dir_all(&wt).unwrap();
        std::fs::create_dir_all(&wt_git).unwrap();
        std::fs::write(wt.join(".git"), format!("gitdir: {}\n", wt_git.display())).unwrap();
        std::fs::write(wt_git.join("HEAD"), "0123456789abcdef0123456789abcdef01234567\n").unwrap();
        assert_eq!(git_branch(&wt).as_deref(), Some("0123456"));
        assert_eq!(git_branch(Path::new("/")), None);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn lists_each_branch_once() {
        let t = |b: Option<&str>, c: &str| TermInfo { cwd: Some(c.into()), branch: b.map(Into::into) };
        let terms = [t(Some("main"), "/h/a"), t(None, "/tmp"), t(Some("x"), "/h/b"), t(Some("main"), "/h/c")];
        assert_eq!(branches(&terms), vec!["main", "x"]);
    }

    #[test]
    fn parses_gh_output() {
        let pr = parse_gh_pr(r#"{"number":12,"state":"OPEN","url":"https://x/pull/12"}"#).unwrap();
        assert_eq!((pr.number, pr.state.as_str()), (12, "open"));
        assert!(parse_gh_pr("no pull requests found").is_none());
    }
}
