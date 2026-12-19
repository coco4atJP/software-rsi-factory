use crate::{
    board,
    core::{self, DecisionModel},
};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OptionalExtension, params};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
    time::{Duration, Instant, SystemTime},
};

type Stamp = (u64, Option<SystemTime>, u64);
pub fn serve(
    c: &mut Connection,
    runs: &Path,
    poll: u64,
    dream_interval: u64,
    model: Option<&dyn DecisionModel>,
) -> Result<()> {
    ensure!(
        (1..=300).contains(&poll) && (dream_interval == 0 || dream_interval >= 60),
        "poll must be 1–300s; Dreaming must be off or at least 60s"
    );
    ensure!(runs.is_dir(), "run log directory does not exist");
    let mut cache = BTreeMap::<PathBuf, (Stamp, bool)>::new();
    eprintln!("Factory observation loop started");
    loop {
        let started = Instant::now();
        let mut failed = 0usize;
        let mut live = BTreeSet::new();
        for result in std::fs::read_dir(runs)? {
            let Ok(entry) = result else {
                failed += 1;
                continue;
            };
            if !entry.file_type().is_ok_and(|x| x.is_dir())
                || !entry.file_name().to_str().is_some_and(board::atom)
            {
                continue;
            }
            let path = entry.path().join("board.jsonl");
            let Ok(meta) = std::fs::symlink_metadata(&path) else {
                continue;
            };
            if !meta.is_file() {
                continue;
            }
            live.insert(path.clone());
            let sig = board::stamp(&meta);
            let error = if let Some((_, err)) = cache.get(&path).filter(|(old, _)| *old == sig) {
                *err
            } else {
                let error = board::import(c, &path, None).is_err();
                if error {
                    eprintln!("Skipped an invalid or unreadable harness board");
                }
                cache.insert(path, (sig, error));
                error
            };
            failed += usize::from(error);
        }
        cache.retain(|p, _| live.contains(p));
        match model {
            Some(model) => core::sync_with_model(c, model)?,
            None => core::sync(c)?,
        };
        let now = chrono::Utc::now().timestamp_millis() as f64 / 1000.0;
        let mut last = c
            .query_row("SELECT last_dream FROM runtime_state WHERE id=1", [], |r| {
                r.get::<_, Option<f64>>(0)
            })
            .optional()?
            .flatten();
        if dream_interval > 0 && last.is_none_or(|v| now - v >= dream_interval as f64) {
            core::dream(c, 3)?;
            last = Some(now);
        }
        c.execute(
            "INSERT OR REPLACE INTO runtime_state VALUES (1,?,?,?)",
            params![now, last, failed],
        )?;
        std::thread::sleep(Duration::from_secs(poll).saturating_sub(started.elapsed()));
    }
}
