//! Local product delivery. Only the controller uses Git. The proposal and review
//! workers receive bounded JSON. Verification gets a fresh export with no Git
//! metadata. These process boundaries do not replace a trusted sandbox runner.
mod audit;
mod swarm;
use super::{
    governance::{Audit, Change, Grade, JsonObject, Policy, product_path},
    read_json, sha, token,
};
use anyhow::{Context, Result, bail, ensure};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{Read, Seek, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::Duration,
};
pub(crate) use swarm::AgentPool;
use wait_timeout::ChildExt;

const REQUEST: usize = 1 << 20;
const REPLY: usize = 1 << 18;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    product: Option<String>,
    repo: PathBuf,
    branch: String,
    paths: Vec<String>,
    worker: PathBuf,
    check: PathBuf,
    reviewer: Option<PathBuf>,
    grading: Option<audit::Settings>,
    #[serde(default)]
    swarm: Vec<swarm::Seat>,
    timeout_secs: Option<u64>,
    #[serde(default)]
    browser: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    patch: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Review {
    approved: bool,
    reason: Option<String>,
}

/// Only transport errors (21 and timeouts) are retryable without spending
/// an implementation attempt. Never leak adapter stderr to the ledger.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AdapterError {
    Configuration,
    Unavailable,
    InvalidOutput,
}

impl std::fmt::Display for AdapterError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Configuration => "delivery adapter configuration error",
            Self::Unavailable => "delivery adapter unavailable",
            Self::InvalidOutput => "invalid delivery adapter response",
        })
    }
}
impl std::error::Error for AdapterError {}

pub fn grade_source(change: &Change) -> &str {
    change
        .audit
        .rationale
        .split_once(' ')
        .map_or("unknown", |(source, _)| source)
}

pub fn needs_human(change: &Change) -> bool {
    matches!(change.audit.grade, Grade::High | Grade::Critical)
}

fn input(bytes: &[u8]) -> Result<File> {
    let mut f = tempfile::tempfile()?;
    f.write_all(bytes)?;
    f.rewind()?;
    Ok(f)
}

/// Never interpret the request, response, or command as shell input. The
/// operator owns the executable and is responsible for its descendants.
fn invoke(exe: &Path, cwd: &Path, request: Value, limit: Duration) -> Result<(bool, Vec<u8>)> {
    let mut bytes = serde_json::to_vec(&request)?;
    bytes.push(b'\n');
    ensure!(bytes.len() <= REQUEST, "delivery request too large");
    let home = tempfile::tempdir()?;
    let mut out = tempfile::tempfile()?;
    let mut child = Command::new(exe)
        .current_dir(cwd)
        .env_clear()
        .env("PATH", "/usr/local/bin:/usr/bin:/bin")
        .env("HOME", home.path())
        .stdin(input(&bytes)?)
        .stdout(out.try_clone()?)
        .stderr(Stdio::null())
        .spawn()
        .context("start delivery adapter")?;
    let status = match child.wait_timeout(limit) {
        Ok(Some(status)) => status,
        result => {
            let _ = child.kill();
            let _ = child.wait();
            result?;
            return Err(AdapterError::Unavailable.into());
        }
    };
    match status.code() {
        Some(0 | 1) => (),
        Some(20) => return Err(AdapterError::Configuration.into()),
        Some(21) => return Err(AdapterError::Unavailable.into()),
        Some(22) => return Err(AdapterError::InvalidOutput.into()),
        _ => bail!("delivery adapter failed"),
    }
    out.rewind()?;
    let mut response = Vec::new();
    out.take(REPLY as u64 + 1).read_to_end(&mut response)?;
    ensure!(response.len() <= REPLY, "delivery response too large");
    Ok((status.success(), response))
}

struct Git<'a>(&'a Path);

impl Git<'_> {
    fn git(&self, args: &[&str]) -> Result<String> {
        self.execute(args, &[], None)
    }

    fn execute(&self, args: &[&str], bytes: &[u8], timestamp: Option<i64>) -> Result<String> {
        let mut cmd = Command::new("git");
        cmd.current_dir(self.0)
            .env_clear()
            .env(
                "PATH",
                std::env::var_os("PATH").context("git requires PATH")?,
            )
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_NO_REPLACE_OBJECTS", "1")
            .env("GIT_TERMINAL_PROMPT", "0")
            .env("LC_ALL", "C")
            .args([
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.file.allow=always",
                "-c",
                "user.name=Factory Controller",
                "-c",
                "user.email=controller@factory.invalid",
                "-c",
                "commit.gpgsign=false",
            ]);
        if let Some(time) = timestamp {
            let date = format!("@{time} +0000");
            cmd.env("GIT_AUTHOR_DATE", &date)
                .env("GIT_COMMITTER_DATE", date);
        }
        let out = cmd.args(args).stdin(input(bytes)?).output()?;
        ensure!(out.status.success(), "delivery git {} failed", args[0]);
        Ok(String::from_utf8(out.stdout)?)
    }

    fn branch(&self, name: &str) -> Result<String> {
        self.git(&["check-ref-format", name])?;
        let rows = self.git(&[
            "for-each-ref",
            "--format=%(refname)%00%(objectname)%00%(symref)%00%(worktreepath)",
            name,
        ])?;
        let parts: Vec<_> = rows.trim_end_matches('\n').split('\0').collect();
        ensure!(
            parts.len() == 4 && parts[0] == name && parts[2].is_empty() && parts[3].is_empty(),
            "need an existing integration branch not checked out in any worktree"
        );
        Ok(parts[1].into())
    }

    fn fetch(&self, from: &Git<'_>, revision: &str) -> Result<()> {
        self.git(&[
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            "--no-auto-maintenance",
            from.0.to_str().context("invalid Git path")?,
            revision,
        ])?;
        Ok(())
    }

    fn files(&self, paths: &[String]) -> Result<Value> {
        let mut files = json!({});
        let mut remaining = REQUEST;
        for path in paths {
            let entry = self.git(&["ls-files", "-s", "-z", "--", path])?;
            let slot = format!(":{path}");
            ensure!(
                (entry.starts_with("100644 ") || entry.starts_with("100755 "))
                    && entry.ends_with(&format!(" 0\t{path}\0"))
                    && entry.matches('\0').count() == 1,
                "delivery requires tracked regular files"
            );
            let size: usize = self.git(&["cat-file", "-s", &slot])?.trim().parse()?;
            remaining = remaining
                .checked_sub(size)
                .context("source files too large")?;
            let data = self.git(&["cat-file", "blob", &slot])?;
            ensure!(!data.contains('\0'), "non-text source file");
            files[path] = Value::String(data);
        }
        Ok(files)
    }

    // Browser discovery reads raw blobs. checkout-index can transform them
    // (e.g. working-tree-encoding or EOL attributes). Never certify different
    // bytes from the ones that will be observed on the next integration sweep.
    fn verify_browser_export(&self, root: &Path) -> Result<()> {
        let index = self.git(&["ls-files", "--stage", "-z"])?;
        let mut files = Vec::new();
        for entry in index.split_terminator('\0') {
            let (meta, path) = entry.split_once('\t').context("invalid index")?;
            let mut fields = meta.split_whitespace();
            ensure!(
                matches!(fields.next(), Some("100644" | "100755")),
                "browser requires regular files"
            );
            let oid = fields.next().context("missing blob id")?;
            let file = root.join(path);
            ensure!(file.symlink_metadata()?.is_file(), "missing exported file");
            files.push((file, oid));
        }
        for group in files.chunks(32) {
            let mut args = vec!["hash-object", "--no-filters", "--"];
            for (path, _) in group {
                args.push(path.to_str().context("non-UTF-8 product path")?);
            }
            let hashes = self.git(&args)?;
            ensure!(
                hashes.lines().eq(group.iter().map(|(_, oid)| *oid)),
                "browser export differs from product blobs"
            );
        }
        Ok(())
    }

    fn check(
        &self,
        exe: &Path,
        issue: &Value,
        limit: Duration,
        replay: Option<(&str, &str)>,
    ) -> Result<Option<String>> {
        let tree = tempfile::tempdir()?;
        let prefix = format!(
            "--prefix={}/",
            tree.path().to_str().context("invalid directory")?
        );
        self.git(&["checkout-index", "--all", &prefix])?;
        let mut request = json!({"issue":issue});
        if let Some((base, phase)) = replay {
            self.verify_browser_export(tree.path())?;
            request["base"] = json!(base);
            request["phase"] = json!(phase);
        }
        let (passed, out) = invoke(exe, tree.path(), request, limit)?;
        if passed {
            return Ok(None);
        }
        // A bounded machine-readable reason can guide the next attempt. Do not
        // put the product's raw test logs into the issue or a model request.
        let reason = serde_json::from_slice::<Value>(&out).unwrap_or(Value::Null);
        Ok(Some(
            reason["code"]
                .as_str()
                .filter(|v| token(v))
                .unwrap_or("candidate-failed")
                .into(),
        ))
    }
}

fn load(config: &Path) -> Result<(Config, PathBuf, PathBuf)> {
    let config = config.canonicalize()?;
    let dir = config
        .parent()
        .context("delivery configuration has no parent")?;
    let cfg: Config = read_json(File::open(&config)?, 65536)?;
    let root = dir.join(&cfg.repo).canonicalize()?;
    ensure!(
        root.is_dir()
            && !config.starts_with(&root)
            && Git(&root)
                .git(&["rev-parse", "--show-prefix"])?
                .trim()
                .is_empty(),
        "use a repository root with external operator configuration"
    );
    Ok((cfg, dir.to_path_buf(), root))
}

/// Bind the controller's product identity to the trusted delivery target.
pub fn product(config: &Path) -> Result<String> {
    let cfg: Config = read_json(File::open(config)?, 65536)?;
    let name = cfg.product.unwrap_or_else(|| "product".into());
    ensure!(token(&name), "invalid delivery product");
    Ok(name)
}

/// A review on one branch or with a particular verifier does not transfer to
/// a different configuration. Operator-managed dependencies of these programs
/// must also stay pinned in the deployment.
fn fingerprint(config: &Path, programs: &[&Path]) -> Result<String> {
    let mut records = Vec::new();
    for path in std::iter::once(&config).chain(programs) {
        let mut digest = Sha256::new();
        std::io::copy(&mut File::open(path)?, &mut digest)?;
        records.push((path.canonicalize()?, format!("{:x}", digest.finalize())));
    }
    Ok(sha(&serde_json::to_vec(&records)?))
}

/// Inspect the integration tip without running adapters or updating anything.
pub fn head(config: &Path) -> Result<String> {
    let (cfg, _, root) = load(config)?;
    Git(&root).branch(&format!("refs/heads/{}", cfg.branch))
}

fn stage(source: &Git<'_>, local: &Git<'_>, base: &str) -> Result<()> {
    let format = if base.len() == 64 { "sha256" } else { "sha1" };
    local.git(&[
        "init",
        "-q",
        "--template=",
        &format!("--object-format={format}"),
    ])?;
    local.fetch(source, base)?;
    local.git(&["read-tree", base])?;
    Ok(())
}

/// Scan only tracked blobs at a single integration tip, without a checkout.
pub(super) fn snapshot(config: &Path, product: &str) -> Result<String> {
    let (mut cfg, _, root) = load(config)?;
    cfg.paths.sort();
    cfg.paths.dedup();
    ensure!(
        cfg.product.as_deref().unwrap_or("product") == product
            && (1..=64).contains(&cfg.paths.len())
            && cfg.paths.iter().all(|p| product_path(p)),
        "invalid scan scope"
    );
    let source = Git(&root);
    let base = source.branch(&format!("refs/heads/{}", cfg.branch))?;
    let scratch = tempfile::tempdir()?;
    let local = Git(scratch.path());
    stage(&source, &local, &base)?;
    let files = local.files(&cfg.paths)?;
    Ok(cfg
        .paths
        .iter()
        .map(|p| files[p].as_str().expect("text file"))
        .collect::<Vec<_>>()
        .join("\n"))
}

/// Hooks can propose or object to a diff. They cannot approve a patch.
pub(super) trait Hooks {
    fn digest(&self) -> &str;
    fn propose(&mut self, request: &Value) -> Result<Option<Vec<u8>>>;
    fn veto(&mut self, point: u8, diff: &str) -> Result<bool>;
    fn check_grant(&self) -> Result<()>;
}

/// Propose, verify and integrate a single issue on an explicitly configured
/// branch. The caller must get independent authorization for the exact Change.
pub fn run(
    config: &Path,
    issue: &Value,
    authorize: impl FnOnce(&Change) -> Result<bool>,
) -> Result<Value> {
    deliver(config, issue, None, None, |_| {}, authorize, Mode::Direct)
}

/// Persist only an independently verified proposal pending authorization.
/// Replaying the bytes never bypasses reproduction, testing, review or the gate.
pub fn run_cached(
    config: &Path,
    issue: &Value,
    cache: &Path,
    authorize: impl FnOnce(&Change) -> Result<bool>,
) -> Result<Value> {
    prepare_cache(cache)?;
    deliver(
        config,
        issue,
        Some(cache),
        None,
        |_| {},
        authorize,
        Mode::Direct,
    )
}

enum Mode<'a> {
    Direct,
    Supervised(&'a AgentPool),
}

pub(super) fn run_extended(
    agents: &AgentPool,
    config: &Path,
    issue: &Value,
    cache: &Path,
    hooks: Option<&mut dyn Hooks>,
    observe: impl FnOnce(&Value),
    authorize: impl FnOnce(&Change) -> Result<bool>,
) -> Result<Value> {
    prepare_cache(cache)?;
    deliver(
        config,
        issue,
        Some(cache),
        hooks,
        observe,
        authorize,
        Mode::Supervised(agents),
    )
}

fn prepare_cache(cache: &Path) -> Result<()> {
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    if let Err(err) = builder.create(cache)
        && err.kind() != std::io::ErrorKind::AlreadyExists
    {
        return Err(err.into());
    }
    let meta = cache.symlink_metadata()?;
    ensure!(meta.is_dir(), "candidate cache must be a private directory");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        ensure!(
            meta.permissions().mode() & 0o077 == 0,
            "candidate cache requires owner-only permissions"
        );
    }
    Ok(())
}

fn pending(path: &Path) -> Result<Option<Vec<u8>>> {
    let meta = match path.symlink_metadata() {
        Ok(info) => info,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    };
    ensure!(meta.is_file(), "invalid cached proposal");
    let mut bytes = Vec::new();
    File::open(path)?
        .take(REPLY as u64 + 1)
        .read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= REPLY, "cached proposal too large");
    Ok(Some(bytes))
}

fn apply_scoped(
    local: &Git<'_>,
    base: &str,
    allowed: &[String],
    data: &[u8],
) -> Result<Vec<String>> {
    let JsonObject(proposal): JsonObject<Proposal> =
        serde_json::from_slice(data).context("invalid delivery proposal")?;
    // Apply to the isolated index only. Derive scope from the actual Git diff
    // (including both sides of a rename), never from a worker's claims.
    local.execute(
        &["apply", "--cached", "--whitespace=error-all", "-"],
        proposal.patch.as_bytes(),
        None,
    )?;
    let changes = local.git(&[
        "diff",
        "--cached",
        "--name-only",
        "--no-renames",
        "-z",
        base,
    ])?;
    let paths: Vec<_> = changes.split_terminator('\0').map(str::to_owned).collect();
    ensure!(
        !paths.is_empty()
            && paths.iter().all(|path| allowed.contains(path))
            && local
                .git(&["diff", "--cached", "--no-renames", "--summary", base])?
                .is_empty(),
        "out-of-scope or non-regular product change"
    );
    Ok(paths)
}

struct Verified {
    root: tempfile::TempDir,
    head: String,
    paths: Vec<String>,
    patch: String,
}

fn deliver(
    config: &Path,
    issue: &Value,
    cache: Option<&Path>,
    mut hooks: Option<&mut dyn Hooks>,
    observe: impl FnOnce(&Value),
    authorize: impl FnOnce(&Change) -> Result<bool>,
    mode: Mode<'_>,
) -> Result<Value> {
    let initial_config = fingerprint(config, &[])?;
    let (mut cfg, dir, root) = load(config)?;
    let product = cfg.product.unwrap_or_else(|| "product".into());
    cfg.paths.sort();
    cfg.paths.dedup();
    ensure!(
        token(&product)
            && issue.is_object()
            && (1..=64).contains(&cfg.paths.len())
            && cfg.paths.iter().all(|p| product_path(p)),
        "invalid delivery scope"
    );
    let secs = cfg.timeout_secs.unwrap_or(60);
    ensure!((1..=1800).contains(&secs), "invalid delivery timeout");
    let limit = Duration::from_secs(secs);
    let adapter = |path: &Path| -> Result<PathBuf> {
        let exe = dir.join(path).canonicalize()?;
        ensure!(
            exe.is_file() && !exe.starts_with(&root),
            "keep adapters outside product"
        );
        Ok(exe)
    };
    let worker = adapter(&cfg.worker)?;
    let check = adapter(&cfg.check)?;
    let reviewer = cfg.reviewer.as_deref().map(adapter).transpose()?;
    ensure!(
        worker != check && !reviewer.as_ref().is_some_and(|r| r == &worker),
        "proposal must be independent of verification"
    );
    let mut programs = vec![worker.as_path(), check.as_path()];
    if let Some(exe) = &reviewer {
        programs.push(exe);
    }
    if let Some(ports) = &mut cfg.grading {
        ports.decision = adapter(&ports.decision)?;
        ports.fallback = ports.fallback.as_deref().map(adapter).transpose()?;
    }
    if let Some(ports) = &cfg.grading {
        for path in std::iter::once(&ports.decision).chain(&ports.fallback) {
            ensure!(
                !programs.contains(&path.as_path()),
                "grading requires independent adapters"
            );
            programs.push(path.as_path());
        }
    }
    ensure!(cfg.swarm.len() <= 3, "at most three peer workers");
    let mut names = std::collections::BTreeSet::from(["primary"]);
    for seat in &mut cfg.swarm {
        seat.worker = adapter(&seat.worker)?;
    }
    for seat in &cfg.swarm {
        ensure!(
            token(&seat.id) && names.insert(&seat.id),
            "invalid or duplicate worker id"
        );
        ensure!(
            !programs.contains(&seat.worker.as_path()),
            "use distinct peer adapters"
        );
        programs.push(&seat.worker);
    }
    let contract = fingerprint(config, &programs)?;
    ensure!(
        fingerprint(config, &[])? == initial_config,
        "delivery configuration changed"
    );
    let source = Git(&root);
    let branch = format!("refs/heads/{}", cfg.branch);
    let base = source.branch(&branch)?;
    let scratch = tempfile::tempdir()?;
    let local = Git(scratch.path());
    stage(&source, &local, &base)?;
    let files = local.files(&cfg.paths)?;
    ensure!(
        cfg.browser || issue.get("browser").is_none(),
        "browser evidence requires replay"
    );
    if local
        .check(
            &check,
            issue,
            limit,
            cfg.browser.then_some((&base, "baseline")),
        )?
        .is_none()
    {
        return Ok(
            json!({"state":"unreproduced","base":base,"feedback":{"code":"baseline-passed"}}),
        );
    }

    let scope = match &hooks {
        Some(h) => sha(&serde_json::to_vec(&(&contract, h.digest()))?),
        None => contract.clone(),
    };
    let key = sha(&serde_json::to_vec(&(issue, &base, &scope))?);
    let entry = cache.map(|dir| dir.join(&key));
    let request = json!({"issue":issue,"base":base,"paths":cfg.paths,"files":files});
    let supplied = match entry.as_deref().map(pending).transpose()?.flatten() {
        Some(cached) => Some(cached),
        None => match hooks.as_deref_mut() {
            Some(h) => h.propose(&request)?,
            None => None,
        },
    };
    // A candidate owns its private index and Git objects through the final CAS.
    // Rejected candidates never donate objects or a verdict to another worker.
    let mut first = Some(scratch);
    let mut observed = Some(observe);
    let mut checked = std::collections::BTreeSet::new();
    let mut verify = |data: &[u8], parallel: bool| -> Result<Result<Verified, Value>> {
        let root = if let Some(root) = first.take() {
            root
        } else {
            let root = tempfile::tempdir()?;
            stage(&source, &Git(root.path()), &base)?;
            root
        };
        let local = Git(root.path());
        let paths = match apply_scoped(&local, &base, &cfg.paths, data) {
            Ok(paths) => paths,
            Err(_) if parallel => return Ok(Err(json!({"state":"invalid-patch"}))),
            Err(error) => return Err(error),
        };
        let changed = local.files(&paths)?;
        if !parallel && let Some(observe) = observed.take() {
            observe(&changed);
        }
        let tree = local.git(&["write-tree"])?;
        // Identical proposals for the same parent must produce the same ID when
        // retried after a human review.
        let time: i64 = local
            .git(&["show", "-s", "--format=%ct", &base])?
            .trim()
            .parse()?;
        let head = local
            .execute(
                &[
                    "commit-tree",
                    tree.trim(),
                    "-p",
                    &base,
                    "-m",
                    "Factory verified product candidate",
                ],
                &[],
                Some(time.checked_add(1).context("invalid parent time")?),
            )?
            .trim()
            .to_string();

        if !checked.insert(head.clone()) {
            return Ok(Err(json!({"state":"duplicate"})));
        }
        let outcome = |state: &str, code: &str| json!({"state":state,"base":base,"head":head,"paths":paths,"feedback":{"code":code}});
        let patch = local.git(&["diff", "--no-ext-diff", "--no-textconv", &base, &head])?;
        if let Some(h) = hooks.as_deref_mut()
            && h.veto(1, &patch)?
        {
            return Ok(Err(outcome("review-rejected", "runtime-precheck")));
        }
        if let Some(code) = local.check(
            &check,
            issue,
            limit,
            cfg.browser.then_some((&base, "candidate")),
        )? {
            return Ok(Err(outcome("test-failed", &code)));
        }
        if let Some(exe) = &reviewer {
            let (ok, data) = invoke(
                exe,
                tempfile::tempdir()?.path(),
                json!({"issue":issue,"base":base,"head":head,"paths":paths,"patch":patch}),
                limit,
            )?;
            ensure!(ok, "delivery reviewer failed");
            let JsonObject(review): JsonObject<Review> =
                serde_json::from_slice(&data).context("invalid delivery review")?;
            if !review.approved {
                let reason = review
                    .reason
                    .as_deref()
                    .filter(|s| token(s))
                    .unwrap_or("review-rejected");
                return Ok(Err(outcome("review-rejected", reason)));
            }
        }
        ensure!(
            fingerprint(config, &programs)? == contract,
            "delivery contract changed during verification"
        );
        if let Some(h) = hooks.as_deref_mut()
            && h.veto(2, &patch)?
        {
            return Ok(Err(outcome("review-rejected", "runtime-postcheck")));
        }

        if let Some(observe) = observed.take() {
            observe(&changed);
        }
        Ok(Ok(Verified {
            root,
            head,
            paths,
            patch,
        }))
    };
    let mut report = Value::Null;
    let (data, verified) = if let Some(data) = supplied {
        (data, None)
    } else if !cfg.swarm.is_empty() {
        let agents = match mode {
            Mode::Direct => None,
            Mode::Supervised(pool) => Some(pool),
        };
        let attempts = swarm::proposals(&cfg.swarm, &worker, agents, &scope, &request, limit)?;
        let mut winner = None;
        let mut rejected = None;
        let selected = swarm::choose(attempts, |data| match verify(data, true)? {
            Ok(candidate) => {
                winner = Some(candidate);
                Ok("passed")
            }
            Err(verdict) => {
                let state = match verdict["state"].as_str() {
                    Some("duplicate") => "duplicate",
                    Some("test-failed") => "test-failed",
                    Some("review-rejected") => "review-rejected",
                    _ => "invalid-patch",
                };
                // Hand off a real reason from independent verification. Prefer
                // a review after a passing test to a shallower test failure.
                if state == "review-rejected" || (state == "test-failed" && rejected.is_none()) {
                    rejected = Some(verdict);
                }
                Ok(state)
            }
        })?;
        report = selected.report;
        let Some(data) = selected.data else {
            if let Some(mut result) = rejected {
                result["swarm"] = report;
                return Ok(result);
            }
            return Ok(
                json!({"state":"test-failed","base":base,"feedback":{"code":"swarm-no-pass"},"swarm":report}),
            );
        };
        (data, winner)
    } else {
        let (ok, data) = invoke(&worker, tempfile::tempdir()?.path(), request, limit)?;
        ensure!(ok, "delivery proposer failed");
        (data, None)
    };
    let Verified {
        root: verified_root,
        head,
        paths,
        patch,
    } = match verified {
        Some(candidate) => candidate,
        None => match verify(&data, false)? {
            Ok(candidate) => candidate,
            Err(verdict) => return Ok(verdict),
        },
    };
    let local = Git(verified_root.path());
    let outcome = |state: &str, code: &str| {
        let mut item =
            json!({"state":state,"base":base,"head":head,"paths":paths,"feedback":{"code":code}});
        if !report.is_null() {
            item["swarm"] = report.clone();
        }
        item
    };
    let change = Change {
        product,
        base: base.clone(),
        head: head.clone(),
        paths: paths.clone(),
        tested_head: head.clone(),
        checks_passed: true,
        audit: audit::assess(
            cfg.grading.as_ref(),
            &paths,
            &patch,
            reviewer.is_some(),
            &head,
            &scope,
            limit,
        )?,
    };
    ensure!(
        fingerprint(config, &programs)? == contract,
        "grading contract changed during assessment"
    );
    let gate = Policy::default().merge_gate(&change, None);
    // Only cycle's supervised gate obtains an explicit digest-bound operator
    // approval. A generic caller returning true cannot approve elevated risk.
    if !gate.allowed()
        && !(matches!(mode, Mode::Supervised(_))
            && needs_human(&change)
            && gate.reason == "risk-threshold")
    {
        let mut result = outcome("blocked", &gate.reason);
        result["grade"] = json!(change.audit.grade);
        result["grade_source"] = json!(grade_source(&change));
        return Ok(result);
    }
    if !authorize(&change)? {
        let mut result = outcome("blocked", "monitor-denied");
        if let (Some(dir), Some(file)) = (cache, &entry) {
            let mut candidate = tempfile::NamedTempFile::new_in(dir)?;
            candidate.write_all(&data)?;
            candidate.as_file().sync_all()?;
            candidate.persist(file)?;
            result["candidate"] = json!(key);
        }
        return Ok(result);
    }
    // Import only objects. No checkout, refspec, remote, production, or push.
    source.fetch(&local, &head)?;
    ensure!(source.branch(&branch)? == base, "stale integration branch");
    ensure!(
        fingerprint(config, &programs)? == contract,
        "delivery contract changed after authorization"
    );
    if let Some(h) = hooks {
        h.check_grant()?;
    }
    source.git(&["update-ref", "--no-deref", &branch, &head, &base])?;
    // The Git CAS is final even if cache cleanup fails.
    if let Some(path) = entry {
        let _ = fs::remove_file(path);
    }
    Ok(outcome("merged", "accepted"))
}
