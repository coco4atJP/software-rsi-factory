use serde_json::{Value, json};
use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    path::Path,
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

struct Service(Child, u16);
impl Service {
    fn start(db: &Path, args: &[&str], on_http: bool) -> Self {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_factory"));
        cmd.arg("--db")
            .arg(db)
            .args(args)
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        let port = if on_http {
            let socket = TcpListener::bind("127.0.0.1:0").unwrap();
            let port = socket.local_addr().unwrap().port();
            drop(socket);
            cmd.arg("--port").arg(port.to_string());
            port
        } else {
            0
        };
        Self(cmd.spawn().unwrap(), port)
    }
}
impl Drop for Service {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn eventually<T>(mut f: impl FnMut() -> Option<T>) -> T {
    let stop = Instant::now() + Duration::from_secs(8);
    loop {
        if let Some(value) = f() {
            return value;
        }
        assert!(
            Instant::now() < stop,
            "service did not reach the expected state"
        );
        thread::sleep(Duration::from_millis(50));
    }
}
fn request(
    port: u16,
    method: &str,
    path: &str,
    origin: Option<&str>,
    body: &str,
) -> Option<(u16, String)> {
    send_request(
        port,
        method,
        path,
        &format!("127.0.0.1:{port}"),
        &[],
        origin,
        body,
    )
}

fn send_request(
    port: u16,
    method: &str,
    path: &str,
    host: &str,
    headers: &[(&str, &str)],
    origin: Option<&str>,
    body: &str,
) -> Option<(u16, String)> {
    let mut s = TcpStream::connect(("127.0.0.1", port)).ok()?;
    s.set_read_timeout(Some(Duration::from_secs(2))).ok()?;
    let mut req = format!("{method} {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n");
    for (key, value) in headers {
        req += &format!("{key}: {value}\r\n");
    }
    if let Some(origin) = origin {
        req += &format!("Origin: {origin}\r\n");
    }
    if method == "POST" {
        req += &format!(
            "Content-Type: application/json\r\nContent-Length: {}\r\n",
            body.len()
        );
    }
    req += "\r\n";
    req += body;
    s.write_all(req.as_bytes()).ok()?;
    let mut response = String::new();
    s.read_to_string(&mut response).ok()?;
    let (head, body) = response.split_once("\r\n\r\n")?;
    let status = head.split_ascii_whitespace().nth(1)?.parse().ok()?;
    Some((status, body.into()))
}
#[test]
fn browser_contract_through_daemon_and_read_only_dashboard() {
    let base = tempfile::tempdir().unwrap();
    let db = base.path().join("factory.sqlite3");
    let runs = base.path().join("runs");
    let run = runs.join("run-demo");
    std::fs::create_dir_all(&run).unwrap();
    std::fs::write(
        run.join("board.jsonl"),
        "{\"ts\":\"2026-12-12T09:00:00Z\",\"event\":\"run_start\",\"learned_rule\":\"synthetic-private-rule\"}\n",
    )
    .unwrap();
    let daemon = Service::start(
        &db,
        &[
            "serve",
            "--poll-seconds",
            "1",
            "--dream-interval",
            "60",
            "--runs",
            runs.to_str().unwrap(),
        ],
        false,
    );
    let demo = Service::start(&db, &["feedback-demo"], true);
    let dash = Service::start(&db, &["dashboard"], true);
    assert_eq!(
        eventually(|| request(demo.1, "GET", "/ports", None, "")).0,
        200
    );
    assert!(
        request(demo.1, "GET", "/", None, "")
            .unwrap()
            .1
            .contains("報告窓口のデモ")
    );
    let input =
        json!({"id":"12345678-1234-1234-1234-123456789abc","port":"save","reason":"save-failed"})
            .to_string();
    assert_eq!(
        request(
            demo.1,
            "POST",
            "/api/feedback",
            Some("https://other.invalid"),
            &input
        )
        .unwrap()
        .0,
        403
    );
    let own = format!("http://127.0.0.1:{}", demo.1);
    let accepted = request(demo.1, "POST", "/api/feedback", Some(&own), &input).unwrap();
    assert_eq!(accepted.0, 200);
    assert_eq!(
        serde_json::from_str::<Value>(&accepted.1).unwrap()["duplicate"],
        false
    );
    let replay = request(demo.1, "POST", "/api/feedback", Some(&own), &input).unwrap();
    assert_eq!(
        serde_json::from_str::<Value>(&replay.1).unwrap()["duplicate"],
        true
    );
    for module in [
        "/observation.mjs",
        "/browser-friction.mjs",
        "/user-feedback.mjs",
        "/tester-capture.mjs",
    ] {
        assert_eq!(request(demo.1, "GET", module, None, "").unwrap().0, 200);
    }
    assert_eq!(
        request(dash.1, "GET", "/tester-capture.mjs", None, "")
            .unwrap()
            .0,
        404
    );
    let runtime = json!({"kind":"runtime","id":"12345678-1234-1234-1234-123456789abc","port":"save","code":"save-timeout"})
        .to_string();
    assert_eq!(
        request(demo.1, "POST", "/api/observation", Some(&own), &runtime)
            .unwrap()
            .0,
        422
    );
    let (_, manifest_json) = request(demo.1, "GET", "/ports", None, "").unwrap();
    let manifest: Value = serde_json::from_str(&manifest_json).unwrap();
    assert!(manifest.get("runtime").is_none());
    assert!(manifest["ports"]["general"]["reasons"]["feature-request"].is_string());
    let signal = json!({"kind":"interaction","id":"12345678-1234-1234-1234-123456789abc","port":"save","code":"blocked-action"})
        .to_string();
    for (server, origin, code) in [
        (demo.1, Some("https://outside.invalid"), 403),
        (dash.1, Some(own.as_str()), 404),
        (demo.1, Some(own.as_str()), 200),
    ] {
        assert_eq!(
            request(server, "POST", "/api/observation", origin, &signal)
                .unwrap()
                .0,
            code
        );
    }
    let status = |port| {
        let (code, data) = request(port, "GET", "/api/status", None, "")?;
        if code == 200 {
            serde_json::from_str::<Value>(&data).ok()
        } else {
            None
        }
    };
    let visible = eventually(|| {
        status(dash.1).filter(|s| {
            s["issues"]["needs-triage"] == 1 && s["events"].as_array().is_some_and(|x| x.len() == 1)
        })
    });
    assert_eq!(visible["feedback_ports"]["save"], 1);
    assert_eq!(visible["issue_items"][0]["code"], "save-failed");
    assert!(visible["last_dream"].is_number());
    assert!(
        request(dash.1, "GET", "/", None, "")
            .unwrap()
            .1
            .contains("save-failed")
    );
    let html = request(dash.1, "GET", "/", None, "").unwrap().1;
    assert!(html.contains("常駐中"));
    assert!(html.contains("固定の合成ケース"));
    assert!(html.contains("2 件改善"));
    assert!(html.contains("処理レポート"));
    assert!(html.contains("run-demo"));
    assert!(!html.contains("学んだルール"));
    assert!(!html.contains("synthetic-private-rule"));
    assert_eq!(visible["processing_report"]["run"], "run-demo");
    assert_eq!(visible["processing_report"]["event_total"], 1);
    assert!(!visible.to_string().contains("synthetic-private-rule"));
    assert_eq!(visible["policy"], "exact-v1");
    assert_eq!(visible["feedback_total"], 1);
    assert_eq!(
        request(dash.1, "POST", "/api/status", None, "").unwrap().0,
        404
    );
    assert!(html.contains("STATION INSPECTOR"));
    assert!(html.contains("ローカル / 詳細 · 読み取り専用"));
    assert!(html.contains(r#"<script src="/dashboard.js" defer>"#));
    assert!(!html.contains("open-approval-btn"));
    let (code, script) = request(dash.1, "GET", "/dashboard.js", None, "").unwrap();
    assert_eq!(code, 200);
    assert!(script.contains("applySnapshot"));
    assert!(!script.contains("/api/approve/"));
    for path in [
        "/api/approve/policy",
        "/api/approve/release",
        "/dashboard.js",
    ] {
        assert_eq!(request(dash.1, "POST", path, None, "{}").unwrap().0, 404);
    }
    assert_proxy_dashboard(&db, false);
    assert_proxy_dashboard(&db, true);
    drop(daemon);
    let _restart = Service::start(
        &db,
        &[
            "serve",
            "--poll-seconds",
            "1",
            "--runs",
            runs.to_str().unwrap(),
        ],
        false,
    );
    let newer = eventually(|| {
        status(dash.1).filter(|s| s["heartbeat"].as_f64() > visible["heartbeat"].as_f64())
    });
    assert_eq!(newer["events"].as_array().unwrap().len(), 1);
    assert_eq!(newer["feedback_ports"]["save"], 1);
}

fn assert_proxy_dashboard(db: &Path, oidc: bool) {
    let host = "factory.example.test";
    let user = "alice@example.test";
    let mut args = vec!["dashboard", "--proxy-host", host, "--proxy-user", user];
    let expected = if oidc {
        args.push("--proxy-oidc");
        "Factory-Verified-User"
    } else {
        "Tailscale-User-Login"
    };
    let wrong_header = if oidc {
        "Tailscale-User-Login"
    } else {
        "Factory-Verified-User"
    };
    let proxy = Service::start(db, &args, true);
    let get = |path, host, headers: &[(&str, &str)]| {
        send_request(proxy.1, "GET", path, host, headers, None, "")
    };
    assert_eq!(eventually(|| get("/", host, &[])).0, 403);
    for path in ["/", "/api/status", "/dashboard.js"] {
        for denied in [
            vec![],
            vec![(expected, "bob@example.test")],
            vec![(wrong_header, user)],
            vec![(expected, user), (expected, user)],
        ] {
            assert_eq!(get(path, host, &denied).unwrap().0, 403);
        }
        assert_eq!(
            get(path, "other.example.test", &[(expected, user)])
                .unwrap()
                .0,
            403
        );
    }
    let authorized = [(expected, user)];
    let (code, status) = get("/api/status", host, &authorized).unwrap();
    assert_eq!(code, 200);
    let status: Value = serde_json::from_str(&status).unwrap();
    assert_eq!(status["feedback_total"], 1);
    for name in [
        "issue_items",
        "events",
        "feedback_ports",
        "next",
        "processing_report",
        "cycle",
    ] {
        assert!(status.get(name).is_none());
    }
    let (code, html) = get("/", host, &authorized).unwrap();
    assert_eq!(code, 200);
    assert!(html.contains("プロキシ / 集計のみ"));
    assert!(!html.contains("save-failed"));
    assert!(!html.contains("処理レポート"));
    assert!(!html.contains("run-demo"));
    assert_eq!(get("/dashboard.js", host, &authorized).unwrap().0, 200);
    for path in ["/api/approve/policy", "/api/approve/release"] {
        assert_eq!(
            send_request(proxy.1, "POST", path, host, &authorized, None, "{}")
                .unwrap()
                .0,
            404
        );
    }
    assert_eq!(get("/?after=01", host, &authorized).unwrap().0, 400);
    assert_eq!(
        get("/tester-capture.mjs", host, &authorized).unwrap().0,
        404
    );
    assert_eq!(
        send_request(proxy.1, "POST", "/api/status", host, &authorized, None, "")
            .unwrap()
            .0,
        404
    );
}

#[test]
fn local_operator_request_reaches_cycle_and_keeps_its_own_receipt() {
    use std::fs;
    let base = tempfile::tempdir().unwrap();
    let db = base.path().join("factory.sqlite3");
    let config = base.path().join("loop.json");
    // Use the actual offline product, workers and monitor. No probes run in
    // this test: the first job can only come from the dashboard request.
    let setup = Command::new("python3")
        .args([
            "-B",
            "-c",
            "
import sys
from pathlib import Path
sys.path.insert(0, 'examples/closed-loop')
import demo
demo.setup(Path(sys.argv[1]))
",
        ])
        .arg(base.path())
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .output()
        .unwrap();
    assert!(setup.status.success(), "{:?}", setup);
    let mut fixture: Value = serde_json::from_slice(&fs::read(&config).unwrap()).unwrap();
    fixture["probes"] = json!([]);
    fs::write(&config, fixture.to_string()).unwrap();
    let tick = || {
        let result = Command::new(env!("CARGO_BIN_EXE_factory"))
            .arg("--db")
            .arg(&db)
            .args(["cycle", "--once", "--config"])
            .arg(&config)
            .output()
            .unwrap();
        assert!(result.status.success(), "{:?}", result);
        serde_json::from_slice::<Value>(&result.stdout).unwrap()
    };
    let api = "/api/operator-requests";
    let dash_args = ["dashboard", "--cycle-config", config.to_str().unwrap()];
    let dash = Service::start(&db, &dash_args, true);
    fn get(port: u16, path: &str) -> Option<Value> {
        let (status, data) = request(port, "GET", path, None, "")?;
        (status == 200).then(|| serde_json::from_str(&data).unwrap())
    }
    assert_eq!(eventually(|| get(dash.1, api))["ready"], false);
    assert!(tick()["delivery"].is_null());
    assert_eq!(get(dash.1, api).unwrap()["ready"], true);
    assert!(
        request(dash.1, "GET", "/", None, "")
            .unwrap()
            .1
            .contains("工場への作業依頼")
    );
    let origin = format!("http://127.0.0.1:{}", dash.1);
    let note = "operator-private synthetic memo";
    let input = json!({"id":"12345678abcd12345678abcdef123456","area":"editor","code":"draft-lost","note":note});
    let post = |origin: Option<&str>, input: &Value| {
        request(dash.1, "POST", api, origin, &input.to_string()).unwrap()
    };
    assert_eq!(post(None, &input).0, 403);
    assert_eq!(post(Some("https://outside.invalid"), &input).0, 403);
    let mut invalid = input.clone();
    invalid["code"] = json!("not-configured");
    assert_eq!(post(Some(&origin), &invalid).0, 422);
    let local_host = format!("127.0.0.1:{}", dash.1);
    let referer = format!("{origin}/");
    let fallback = |origin, referer: &str, site| {
        send_request(
            dash.1,
            "POST",
            api,
            &local_host,
            &[
                ("Sec-Fetch-Site", site),
                ("Referer", referer),
                ("X-Factory-Request", "1"),
            ],
            origin,
            &input.to_string(),
        )
        .unwrap()
    };
    assert_eq!(
        fallback(None, "https://outside.invalid/", "same-origin").0,
        403
    );
    assert_eq!(fallback(None, &referer, "cross-site").0, 403);
    assert_eq!(
        fallback(Some("https://outside.invalid"), &referer, "same-origin").0,
        403
    );
    let result = fallback(None, &referer, "same-origin");
    assert_eq!(result.0, 202);
    let id = serde_json::from_str::<Value>(&result.1).unwrap()["id"].clone();
    assert_eq!(result, post(Some(&origin), &input));
    invalid = input.clone();
    invalid["note"] = json!("changed note");
    assert_eq!(post(Some(&origin), &invalid).0, 422);
    let before = get(dash.1, api).unwrap();
    assert_eq!(before["items"].as_array().unwrap().len(), 1);
    assert_eq!(before["items"][0]["state"], "received");
    assert_eq!(before["items"][0]["note"], note);
    assert!(
        !get(dash.1, "/api/status")
            .unwrap()
            .to_string()
            .contains(note)
    );
    assert_eq!(tick()["delivery"]["state"], "review-rejected");
    let first = get(dash.1, api).unwrap();
    assert_eq!(first["items"][0]["id"], id);
    assert_eq!(first["items"][0]["state"], "queued");
    assert_eq!(first["items"][0]["attempts"], 1);

    assert_eq!(tick()["delivery"]["state"], "merged");
    let merged = get(dash.1, api).unwrap();
    assert_eq!(merged["items"][0]["job"], first["items"][0]["job"]);
    assert_eq!(merged["items"][0]["state"], "merged");
    assert_eq!(merged["items"][0]["attempts"], 2);
    let mut recurrence = input.clone();
    recurrence["id"] = json!("abcdef78abcd12345678abcdef123456");
    assert_eq!(post(Some(&origin), &recurrence).0, 202);
    let two = get(dash.1, api).unwrap();
    assert_eq!(two["items"][0]["state"], "received");
    assert!(two["items"][0]["job"].is_null());
    assert_eq!(two["items"][1]["state"], "merged");
    drop(dash);
    let restarted = Service::start(&db, &dash_args, true);
    assert_eq!(eventually(|| get(restarted.1, api)), two);

    let direct = Service::start(&db, &["dashboard"], true);
    assert_eq!(
        eventually(|| request(direct.1, "GET", api, None, "")).0,
        404
    );
    let proxy = Service::start(
        &db,
        &[
            "dashboard",
            "--proxy-host",
            "factory.example.test",
            "--proxy-user",
            "viewer@example.test",
        ],
        true,
    );
    let via_proxy = |method, path| {
        send_request(
            proxy.1,
            method,
            path,
            "factory.example.test",
            &[
                ("Tailscale-User-Login", "viewer@example.test"),
                ("X-Forwarded-Host", "factory.example.test"),
                ("X-Forwarded-Proto", "https"),
            ],
            None,
            "{}",
        )
    };
    assert_eq!(eventually(|| via_proxy("GET", "/")).0, 200);
    assert!(
        !via_proxy("GET", "/")
            .unwrap()
            .1
            .contains("工場への作業依頼")
    );
    assert_eq!(via_proxy("GET", api).unwrap().0, 404);
    assert_eq!(via_proxy("POST", api).unwrap().0, 404);
}
