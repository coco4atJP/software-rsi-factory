use mu_hackathon_26_12::{board, core, feedback, http, runtime};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use serde_json::{Value, json};
use std::{
    io::{self, Read, Write},
    path::{Path, PathBuf},
    time::Duration,
};

#[derive(Parser)]
#[command(name = "factory", about = "Local Software RSI Factory")]
struct Cli {
    #[arg(long, global = true, default_value = "factory-rust.sqlite3")]
    db: PathBuf,
    #[command(subcommand)]
    command: Action,
}
#[derive(Subcommand)]
enum BoardTask {
    List,
    Claim {
        #[arg(long)]
        persona: String,
        #[arg(long)]
        ticket: String,
    },
    Release {
        #[arg(long)]
        persona: String,
        #[arg(long)]
        ticket: String,
    },
}

#[derive(Subcommand)]
enum Action {
    Demo,
    /// Run the feedback, verification, delivery and self-improvement loop.
    Cycle {
        #[arg(long)]
        require_watch: bool,
        #[arg(long)]
        config: PathBuf,
        #[arg(long)]
        once: bool,
        #[arg(long, default_value_t = 15, value_parser = clap::value_parser!(u64).range(1..=3600))]
        poll_seconds: u64,
    },
    /// Read the latest local cycle, pending approvals and recent outcomes.
    CycleStatus,
    /// Run a disposable, network-free sample from report to verified local merge.
    SwarmDemo {
        /// Exercise automatic release as a tag in the disposable sample only.
        #[arg(long)]
        auto_release: bool,
        /// Use an operator-owned TOML policy instead of the demo defaults.
        #[arg(long, conflicts_with = "auto_release")]
        policy: Option<PathBuf>,
    },
    /// List roles that can collaborate on factory work.
    Personas,
    /// Queue the fixed basket-product report in the local pilot database.
    PilotReport,
    /// Process the known basket report with an operator-supplied tool-free worker.
    PilotRun {
        #[arg(long)]
        worker: PathBuf,
    },
    /// Verify the model connection using only a synthetic proposal (no database writes).
    ModelCheck {
        #[arg(long)]
        worker: PathBuf,
        #[arg(long)]
        model_config: PathBuf,
    },
    /// Send explicit stdin to an operator-selected model with no tools or DB writes.
    ModelPrompt {
        #[arg(long)]
        worker: PathBuf,
        #[arg(long)]
        model_config: PathBuf,
    },
    /// Pick up a sample report unattended, verify, and publish to local staging only.
    PilotServe {
        #[arg(long)]
        reproducer: PathBuf,
        #[arg(long)]
        proposer: PathBuf,
        /// Operator-owned model config, passed only to the proposer.
        #[arg(long)]
        model_config: Option<PathBuf>,
        #[arg(long)]
        staging_dir: PathBuf,
        #[arg(long, default_value_t = 21600)]
        window_seconds: u64,
        #[arg(long, default_value_t = 2)]
        poll_seconds: u64,
        #[arg(long)]
        once: bool,
    },
    /// Freeze a report into a durable and inspectable work order.
    Enqueue {
        issue: String,
        #[arg(long)]
        base: String,
        #[arg(long)]
        expected: String,
        #[arg(long = "path", required = true)]
        paths: Vec<String>,
        #[arg(long, default_value_t = 3)]
        max_attempts: u8,
    },
    /// Inspect a durable work order and its attempts.
    WorkOrder {
        id: String,
    },
    Collect,
    Report,
    Evaluate,
    Promote {
        #[arg(long)]
        approve: bool,
    },
    Rollback,
    Dream {
        #[arg(long, default_value_t = 3)]
        limit: usize,
    },
    Feedback {
        #[arg(long)]
        manifest: PathBuf,
    },
    Observe {
        #[arg(long)]
        manifest: PathBuf,
    },
    ObserveTester {
        #[arg(long)]
        manifest: PathBuf,
    },
    /// Record one independently observed virtual editor QA finding (local fixture only).
    ObserveAgentTester,
    ObserveRuntime {
        #[arg(long)]
        manifest: PathBuf,
    },
    Issues {
        /// Operator-owned OpenAI-compatible connection settings for advisory triage.
        #[arg(long, requires_all = ["decision_worker", "decision_signal_map"])]
        decision_config: Option<PathBuf>,
        #[arg(long, requires = "decision_config")]
        decision_worker: Option<PathBuf>,
        #[arg(long, requires = "decision_config")]
        decision_signal_map: Option<PathBuf>,
        #[arg(long, requires = "decision_config")]
        decision_limit: Option<usize>,
        #[arg(long, default_value = "")]
        after: String,
        #[arg(long, default_value_t = 100)]
        limit: usize,
    },
    SwarmPlan {
        #[arg(long)]
        harness: PathBuf,
        #[arg(long)]
        repo: PathBuf,
        #[arg(long)]
        task: String,
    },
    SwarmImport {
        log: PathBuf,
        #[arg(long)]
        run: Option<String>,
    },
    /// Inspect, claim or release live issue tickets. Without a subcommand, read historical events.
    Board {
        #[arg(long)]
        config: Option<PathBuf>,
        #[command(subcommand)]
        task: Option<BoardTask>,
        #[arg(long)]
        run: Option<String>,
        #[arg(long, default_value_t = 0)]
        after: u64,
        #[arg(long)]
        follow: bool,
        #[arg(long)]
        source_log: Option<PathBuf>,
    },
    Serve {
        #[arg(long)]
        runs: PathBuf,
        #[arg(long, default_value_t = 2)]
        poll_seconds: u64,
        #[arg(long, default_value_t = 0)]
        dream_interval: u64,
        /// Operator-owned System One connection settings for inbox triage.
        #[arg(long, requires_all = ["decision_worker", "decision_signal_map"])]
        decision_config: Option<PathBuf>,
        #[arg(long, requires = "decision_config")]
        decision_worker: Option<PathBuf>,
        #[arg(long, requires = "decision_config")]
        decision_signal_map: Option<PathBuf>,
    },
    Dashboard {
        #[arg(long, default_value_t = 8787)]
        port: u16,
        /// Enable local work requests for the routes in this cycle config.
        #[arg(long, conflicts_with = "proxy_host")]
        cycle_config: Option<PathBuf>,
        /// Explicit DNS name for the read-only dashboard behind a trusted local proxy.
        #[arg(long, requires = "proxy_user")]
        proxy_host: Option<String>,
        /// Exact authenticated viewer identity; repeat to allow multiple viewers.
        #[arg(long, requires = "proxy_host")]
        proxy_user: Vec<String>,
        /// Use Factory-Verified-User from a local OIDC proxy instead of Tailscale-User-Login.
        #[arg(long, requires = "proxy_host")]
        proxy_oidc: bool,
    },
    FeedbackDemo {
        #[arg(long, default_value_t = 8790)]
        port: u16,
        /// Try the report form using your product's observation ports.
        #[arg(long)]
        manifest: Option<PathBuf>,
    },
    CheckMerge,
    CheckRelease,
}

fn show_board(
    db: &mut rusqlite::Connection,
    run: Option<&str>,
    mut after: u64,
    follow: bool,
    source_log: Option<&Path>,
) -> Result<Value> {
    const PAGE: usize = 200;
    let run = match (run, source_log) {
        (None, Some(path)) => Some(board::run_id(path)?),
        (id, _) => id,
    };
    loop {
        if let Some(path) = source_log
            && (!follow || path.exists())
        {
            board::import(db, path, run)?;
        }
        let events = board::read(db, run, after, PAGE, false)?;
        if !follow {
            return Ok(json!(events));
        }
        for event in &events {
            let mut out = io::stdout().lock();
            writeln!(out, "{event}")?;
            out.flush()?;
            after = event["seq"].as_u64().context("invalid board sequence")?;
        }
        if events.len() < PAGE {
            std::thread::sleep(Duration::from_secs(1));
        }
    }
}

fn run(cli: Cli) -> Result<Option<Value>> {
    // Opening the DB may create it. Pure checks, demo and the read-only
    // dashboard must never take this path.
    let open = || core::db(&cli.db);
    let checked = match cli.command {
        Action::Demo => core::demo()?,
        Action::Cycle {
            require_watch,
            config,
            once,
            poll_seconds,
        } => {
            return core::cycle::run(&cli.db, &config, once, poll_seconds, require_watch);
        }
        Action::CycleStatus => core::cycle::status(&cli.db)?,

        Action::SwarmDemo {
            auto_release,
            policy,
        } => {
            let mut config = if let Some(path) = policy {
                let data = std::fs::read_to_string(path)?;
                anyhow::ensure!(data.len() <= 65_536, "policy exceeds size limit");
                toml::from_str(&data)?
            } else {
                core::governance::Policy::default()
            };
            if auto_release {
                config.production = core::governance::Mode::Auto;
            }
            core::swarm_demo::run(config)?
        }
        Action::Personas => json!(core::personas::ROSTER),
        Action::PilotReport => core::pilot::report(&cli.db)?,
        Action::PilotRun { worker } => core::pilot::run(&cli.db, &worker)?,
        Action::ModelCheck {
            worker,
            model_config,
        } => core::pilot::model_check(&worker, &model_config)?,
        Action::ModelPrompt {
            worker,
            model_config,
        } => {
            let mut prompt = String::new();
            io::stdin().take(513).read_to_string(&mut prompt)?;
            core::pilot::model_prompt(&worker, &model_config, &prompt)?
        }
        Action::PilotServe {
            reproducer,
            proposer,
            model_config,
            staging_dir,
            window_seconds,
            poll_seconds,
            once,
        } => {
            return core::pilot_ops::serve(
                &cli.db,
                &staging_dir,
                &reproducer,
                (&proposer, model_config.as_deref()),
                window_seconds,
                poll_seconds,
                once,
            );
        }
        Action::Enqueue {
            issue,
            base,
            expected,
            paths,
            max_attempts,
        } => {
            let mut db = open()?;
            let paths = paths.iter().map(String::as_str).collect::<Vec<_>>();
            let id = core::work_orders::enqueue(
                &mut db,
                &issue,
                &base,
                &expected,
                &paths,
                max_attempts,
            )?;
            core::work_orders::status(&db, &id)?
        }
        Action::WorkOrder { id } => core::work_orders::status(&open()?, &id)?,
        Action::CheckMerge => {
            json!({"ready":core::read_json::<core::MergeCheck>(io::stdin().lock(),4096)?.ready()})
        }
        Action::CheckRelease => {
            json!({"ready":core::read_json::<core::ReleaseCheck>(io::stdin().lock(),4096)?.ready()})
        }
        Action::Dashboard {
            port,
            cycle_config,
            proxy_host,
            proxy_user,
            proxy_oidc,
        } => {
            let proxy = proxy_host
                .as_deref()
                .map(|host| (host, proxy_user.as_slice(), proxy_oidc));
            http::dashboard(&cli.db, port, proxy, cycle_config.as_deref())?;
            return Ok(None);
        }
        Action::FeedbackDemo { port, manifest } => {
            http::product(&cli.db, port, manifest.as_deref())?;
            return Ok(None);
        }
        Action::Collect => core::collect(&mut open()?, io::stdin().lock())?,
        Action::Report => core::report(&open()?)?,
        Action::Evaluate => core::evaluate(&open()?)?,
        Action::Promote { approve } => core::transition(&mut open()?, true, approve)?,
        Action::Rollback => core::transition(&mut open()?, false, false)?,
        Action::Dream { limit } => core::dream(&mut open()?, limit)?,
        Action::Feedback { manifest } => feedback::accept(
            &mut open()?,
            &feedback::load(&manifest)?,
            core::read_json(io::stdin().lock(), 1024)?,
        )?,
        Action::Observe { manifest } => {
            let manifest = feedback::load(&manifest)?;
            let input = core::read_json(io::stdin().lock(), 1024)?;
            feedback::observe(&mut open()?, &manifest, input)?
        }
        Action::ObserveAgentTester => {
            let input = core::read_json(io::stdin().lock(), 1024)?;
            feedback::observe_agent_tester(&mut open()?, input)?
        }
        Action::ObserveTester { manifest } => {
            let manifest = feedback::load(&manifest)?;
            let input = core::read_json(io::stdin().lock(), 1024)?;
            feedback::observe_tester(&mut open()?, &manifest, input)?
        }
        Action::ObserveRuntime { manifest } => {
            let manifest = feedback::load(&manifest)?;
            let input = core::read_json(io::stdin().lock(), 1024)?;
            feedback::observe_runtime(&mut open()?, &manifest, input)?
        }
        Action::Issues {
            after,
            limit,
            decision_config,
            decision_worker,
            decision_signal_map,
            decision_limit,
        } => {
            let mut issues = core::issues(&open()?, &after, limit)?;
            if let (Some(config), Some(worker), Some(signals)) =
                (decision_config, decision_worker, decision_signal_map)
            {
                core::AdvisoryTriage::new(&worker, &config, &signals)?
                    .annotate_issues(&mut issues, decision_limit.unwrap_or(3))?;
            }
            json!(issues)
        }
        Action::SwarmPlan {
            harness,
            repo,
            task,
        } => board::plan(&mut open()?, &harness, &repo, &task)?,
        Action::SwarmImport { log, run } => board::import(&mut open()?, &log, run.as_deref())?,
        Action::Serve {
            runs,
            poll_seconds,
            dream_interval,
            decision_config,
            decision_worker,
            decision_signal_map,
        } => {
            let model = match (decision_config, decision_worker, decision_signal_map) {
                (Some(config), Some(worker), Some(signals)) => {
                    Some(core::RemoteTriage::new(&worker, &config, &signals)?)
                }
                _ => None,
            };
            let model = model.as_ref().map(|m| m as &dyn core::DecisionModel);
            runtime::serve(&mut open()?, &runs, poll_seconds, dream_interval, model)?;
            return Ok(None);
        }

        Action::Board {
            run,
            after,
            follow,
            source_log,
            task,
            config,
        } => {
            if let Some(task) = task {
                anyhow::ensure!(
                    run.is_none() && !follow && after == 0 && source_log.is_none(),
                    "history filters cannot be combined with live tickets"
                );
                let config = config.context("board tasks require --config")?;
                let (action, who, id) = match &task {
                    BoardTask::List => ("list", None, None),
                    BoardTask::Claim { persona, ticket } => {
                        ("claim", Some(persona.as_str()), Some(ticket.as_str()))
                    }
                    BoardTask::Release { persona, ticket } => {
                        ("release", Some(persona.as_str()), Some(ticket.as_str()))
                    }
                };
                core::cycle::board_action(&cli.db, &config, action, who, id)?
            } else {
                anyhow::ensure!(config.is_none(), "use board --config PATH list");
                show_board(
                    &mut open()?,
                    run.as_deref(),
                    after,
                    follow,
                    source_log.as_deref(),
                )?
            }
        }
    };
    Ok(Some(checked))
}

fn main() -> std::process::ExitCode {
    let result = run(Cli::parse()).and_then(|v| {
        if let Some(value) = v {
            let mut out = io::stdout().lock();
            serde_json::to_writer_pretty(&mut out, &value)?;
            writeln!(out)?;
        }
        Ok(())
    });
    match result {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("error: {e:#}");
            std::process::ExitCode::from(2)
        }
    }
}
