//! Independent proposers operate on the same snapshot. They never share a
//! checkout, database, model context or an approval channel. Only the
//! controller may test candidates and authorize a single integration.
use super::*;
use std::{
    collections::BTreeMap,
    io::{BufRead, BufReader},
    process::{Child, ChildStdin, ChildStdout},
    sync::{Mutex, mpsc},
    thread,
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Seat {
    pub id: String,
    pub worker: PathBuf,
    #[serde(default)]
    pub resident: bool,
}

struct Pipes(ChildStdin, BufReader<ChildStdout>);
struct Session {
    child: Child,
    pipes: Option<Pipes>,
    _home: tempfile::TempDir,
}

impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

// Every request gets a fresh nonce. A late line, stray diagnostic or a stale
// response after a worker restart must not become another job's patch.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    nonce: String,
    status: u8,
    patch: Option<String>,
}

impl Session {
    fn new(path: &Path) -> Result<Self> {
        let home = tempfile::tempdir()?;
        let mut child = Command::new(path)
            .current_dir(home.path())
            .env_clear()
            .env("HOME", home.path())
            .env("PATH", "/usr/local/bin:/usr/bin:/bin")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let pipes = Pipes(
            child.stdin.take().context("missing worker input")?,
            BufReader::new(child.stdout.take().context("missing worker output")?),
        );
        Ok(Self {
            child,
            pipes: Some(pipes),
            _home: home,
        })
    }

    fn call(&mut self, request: &Value, limit: Duration) -> Result<Vec<u8>> {
        let nonce = uuid::Uuid::new_v4().to_string();
        let mut data = serde_json::to_vec(&json!({"nonce":nonce,"request":request}))?;
        ensure!(data.len() <= REQUEST + 128, "resident request too large");
        data.push(b'\n');
        let mut pipes = self.pipes.take().context("resident worker closed")?;
        let (send, recv) = mpsc::sync_channel(1);
        // Time out the entire exchange, including writes to a non-reading child.
        thread::Builder::new().spawn(move || {
            let response = (|| -> std::io::Result<Vec<u8>> {
                pipes.0.write_all(&data)?;
                pipes.0.flush()?;
                let mut line = Vec::new();
                (&mut pipes.1)
                    .take(REPLY as u64 + 129)
                    .read_until(b'\n', &mut line)?;
                Ok(line)
            })();
            let _ = send.send((pipes, response));
        })?;
        let (pipes, response) = recv
            .recv_timeout(limit)
            .map_err(|_| AdapterError::Unavailable)?;
        self.pipes = Some(pipes);
        let line = response.map_err(|_| AdapterError::Unavailable)?;
        ensure!(line.last() == Some(&b'\n'), AdapterError::Unavailable);
        let JsonObject(r): JsonObject<Reply> =
            serde_json::from_slice(&line).map_err(|_| AdapterError::InvalidOutput)?;
        ensure!(r.nonce == nonce, AdapterError::InvalidOutput);
        match (r.status, r.patch) {
            (0, Some(patch)) => {
                let data = serde_json::to_vec(&json!({"patch":patch}))?;
                ensure!(data.len() <= REPLY, AdapterError::InvalidOutput);
                Ok(data)
            }
            (20, None) => Err(AdapterError::Configuration.into()),
            (21, None) => Err(AdapterError::Unavailable.into()),
            _ => Err(AdapterError::InvalidOutput.into()),
        }
    }
}

/// A resident belongs to one route and exact delivery contract. Recycle it on
/// any protocol/transport failure, pause, config change, eviction or shutdown.
#[derive(Default)]
pub(crate) struct AgentPool(Mutex<BTreeMap<String, Session>>);

impl AgentPool {
    pub(crate) fn clear(&self) {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }
    fn call(&self, seat: &Seat, scope: &str, request: &Value, limit: Duration) -> Result<Vec<u8>> {
        let key = sha(&serde_json::to_vec(&(
            scope,
            &seat.id,
            &request["issue"]["area"],
            &request["issue"]["code"],
        ))?);
        let mut child = match self
            .0
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(&key)
        {
            Some(child) => child,
            None => Session::new(&seat.worker)?,
        };
        let reply = child.call(request, limit)?;
        let mut pool = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if pool.len() >= 8 {
            pool.pop_first();
        }
        pool.insert(key, child);
        Ok(reply)
    }
}

pub(super) fn proposals(
    seats: &[Seat],
    primary: &Path,
    pool: Option<&AgentPool>,
    scope: &str,
    request: &Value,
    limit: Duration,
) -> Result<Vec<(String, Result<Vec<u8>>)>> {
    let once = |path: &Path| {
        let (ok, data) = invoke(path, tempfile::tempdir()?.path(), request.clone(), limit)?;
        ensure!(ok, "proposal refused");
        Ok(data)
    };
    thread::scope(|threads| {
        let mut handles = vec![(
            "primary".into(),
            thread::Builder::new().spawn_scoped(threads, || once(primary))?,
        )];
        for seat in seats {
            let handle = thread::Builder::new().spawn_scoped(threads, move || {
                if seat.resident {
                    let fallback = AgentPool::default();
                    pool.unwrap_or(&fallback).call(seat, scope, request, limit)
                } else {
                    once(&seat.worker)
                }
            })?;
            handles.push((seat.id.clone(), handle));
        }
        handles
            .into_iter()
            .map(|(id, h)| {
                Ok((
                    id,
                    h.join().map_err(|_| anyhow::anyhow!("proposer panicked"))?,
                ))
            })
            .collect()
    })
}

pub(super) struct Selection {
    pub data: Option<Vec<u8>>,
    pub report: Value,
}

/// Use the operator's order, never speed or a self-reported confidence. No
/// verdict here conveys authority. The controller independently verifies
/// candidates and still grades the winner and checks authorization.
pub(super) fn choose(
    proposals: Vec<(String, Result<Vec<u8>>)>,
    mut trial: impl FnMut(&[u8]) -> Result<&'static str>,
) -> Result<Selection> {
    let mut seats = vec![];
    let mut selected = None;
    let mut winner = None;
    let mut unavailable = false;
    let mut seen = std::collections::BTreeSet::new();
    for (id, result) in proposals {
        let outcome = match result {
            Ok(data) if !seen.insert(sha(&data)) => "duplicate",
            Ok(_) if selected.is_some() => "standby",
            Ok(data) => {
                let outcome = trial(&data)?;
                if outcome == "passed" {
                    selected = Some(data);
                    winner = Some(id.clone());
                }
                outcome
            }
            Err(e) if e.downcast_ref::<AdapterError>() == Some(&AdapterError::Unavailable) => {
                unavailable = true;
                "unavailable"
            }
            Err(_) => "adapter-error",
        };
        seats.push(json!({"id":id,"outcome":outcome}));
    }
    if selected.is_none() && unavailable {
        return Err(AdapterError::Unavailable.into());
    }
    Ok(Selection {
        data: selected,
        report: json!({"seats":seats,"winner":winner}),
    })
}
