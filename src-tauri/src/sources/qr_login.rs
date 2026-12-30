use base64::Engine as _;
use futures_util::{SinkExt, StreamExt};
use regex::Regex;
use reqwest::header::SET_COOKIE;
use reqwest::{redirect::Policy, Client, Response};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Arc, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::net::TcpStream;
use tokio::sync::Mutex;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{connect_async, MaybeTlsStream, WebSocketStream};

use super::{parse_qq_cookie, UA_DESKTOP};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QrStartResult {
    pub session_id: String,
    pub provider: String,
    pub qr_data_url: String,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QrPollResult {
    pub status: String, // "waiting" | "scanned" | "confirmed" | "expired" | "error"
    pub message: String,
    pub cookie_str: Option<String>,
    pub nickname: Option<String>,
}

fn hash33(text: &str, seed: i64) -> i64 {
    let mut e = seed;
    for ch in text.chars() {
        e = e.wrapping_add(e << 5).wrapping_add(ch as i64);
    }
    e & 2147483647
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

fn collect_set_cookies(resp: &Response, jar: &mut HashMap<(String, String), String>) {
    let default_domain = resp
        .url()
        .host_str()
        .unwrap_or("")
        .to_ascii_lowercase();
    for val in resp.headers().get_all(SET_COOKIE) {
        let Ok(raw) = val.to_str() else { continue };
        let mut parts = raw.split(';');
        let Some(first) = parts.next() else { continue };
        let Some((k, v)) = first.split_once('=') else { continue };
        let name = k.trim().to_string();
        let value = v.trim().to_string();
        if name.is_empty() {
            continue;
        }
        let mut domain = default_domain.clone();
        for attr in parts {
            let a = attr.trim();
            if let Some((ak, av)) = a.split_once('=') {
                if ak.trim().eq_ignore_ascii_case("domain") {
                    domain = av.trim().trim_start_matches('.').to_ascii_lowercase();
                }
            }
        }
        if value.is_empty() {
            jar.remove(&(name, domain));
        } else {
            jar.insert((name, domain), value);
        }
    }
}

fn find_cookie(jar: &HashMap<(String, String), String>, name: &str, domain_suffix: &str) -> String {
    for ((k, dom), v) in jar {
        if k == name && (domain_suffix.is_empty() || dom.contains(domain_suffix)) && !v.is_empty() {
            return v.clone();
        }
    }
    String::new()
}

fn cookie_header_for_url(jar: &HashMap<(String, String), String>, url: &str) -> String {
    let host = reqwest::Url::parse(url)
        .ok()
        .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
        .unwrap_or_default();
    let mut pairs = Vec::new();
    for ((k, dom), v) in jar {
        if dom.is_empty() || host == *dom || host.ends_with(&format!(".{dom}")) {
            pairs.push(format!("{k}={v}"));
        }
    }
    pairs.join("; ")
}

// ----------------- 1. QQ 网页扫码会话 ----------------- //

pub struct QqWebQrSession {
    client: Client,
    noredirect_client: Client,
    jar: HashMap<(String, String), String>,
    pt_login_sig: String,
    qrsig: String,
}

impl QqWebQrSession {
    const XLOGIN_URL: &'static str = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=716027609&daid=383&style=33&login_text=%E7%99%BB%E5%BD%95&hide_title_bar=1&hide_border=1&target=self&s_url=https%3A%2F%2Fgraph.qq.com%2Foauth2.0%2Flogin_jump&pt_3rd_aid=100497308&pt_feedback_link=https%3A%2F%2Fsupport.qq.com%2Fproducts%2F77942";
    const AUTHORIZE_URL: &'static str = "https://graph.qq.com/oauth2.0/authorize";
    const REDIRECT_URI: &'static str = "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com/";
    const MUSICU_URL: &'static str = "https://u.y.qq.com/cgi-bin/musicu.fcg";

    pub fn new() -> Self {
        let client = Client::builder()
            .user_agent(UA_DESKTOP)
            .timeout(Duration::from_secs(10))
            .build()
            .unwrap_or_else(|_| Client::new());
        let noredirect_client = Client::builder()
            .user_agent(UA_DESKTOP)
            .redirect(Policy::none())
            .timeout(Duration::from_secs(10))
            .build()
            .unwrap_or_else(|_| Client::new());
        Self {
            client,
            noredirect_client,
            jar: HashMap::new(),
            pt_login_sig: String::new(),
            qrsig: String::new(),
        }
    }

    pub async fn fetch_qr(&mut self) -> Result<Vec<u8>, String> {
        self.jar.clear();
        let r1 = self
            .client
            .get(Self::XLOGIN_URL)
            .header("Referer", "https://y.qq.com/")
            .send()
            .await
            .map_err(|e| format!("初始化 QQ 登录页失败: {e}"))?;
        collect_set_cookies(&r1, &mut self.jar);
        let _ = r1.bytes().await;

        self.pt_login_sig = find_cookie(&self.jar, "pt_login_sig", "");
        let qr_url = format!(
            "https://ssl.ptlogin2.qq.com/ptqrshow?appid=716027609&e=2&l=M&s=3&d=72&v=4&t={:.6}&daid=383&pt_3rd_aid=100497308",
            now_secs()
        );
        let ck_hdr = cookie_header_for_url(&self.jar, &qr_url);
        let mut req2 = self
            .client
            .get(&qr_url)
            .header("Referer", "https://xui.ptlogin2.qq.com/");
        if !ck_hdr.is_empty() {
            req2 = req2.header("Cookie", ck_hdr);
        }
        let r2 = req2.send().await.map_err(|e| format!("拉取 QQ 二维码失败: {e}"))?;
        collect_set_cookies(&r2, &mut self.jar);
        let png_bytes = r2.bytes().await.map_err(|e| format!("{e}"))?.to_vec();

        self.qrsig = find_cookie(&self.jar, "qrsig", "");
        if !png_bytes.starts_with(b"\x89PNG") || self.qrsig.is_empty() {
            return Err("未能获取到有效的 QQ 登录二维码或 qrsig 会话".to_string());
        }
        Ok(png_bytes)
    }

    pub async fn poll(&mut self) -> QrPollResult {
        if self.qrsig.is_empty() {
            return QrPollResult {
                status: "error".into(),
                message: "扫码会话未初始化，请刷新二维码".into(),
                cookie_str: None,
                nickname: None,
            };
        }
        let tok = hash33(&self.qrsig, 0);
        let poll_url = format!(
            "https://ssl.ptlogin2.qq.com/ptqrlogin?u1={}&ptqrtoken={}&ptredirect=0&h=1&t=1&g=1&from_ui=1&ptlang=2052&action=0-0-{}&js_ver=20102616&js_type=1&login_sig={}&pt_uistyle=40&aid=716027609&daid=383&pt_3rd_aid=100497308&",
            urlencoding::encode("https://graph.qq.com/oauth2.0/login_jump"),
            tok,
            now_ms(),
            urlencoding::encode(&self.pt_login_sig)
        );
        let ck_hdr = cookie_header_for_url(&self.jar, &poll_url);
        let mut req = self
            .client
            .get(&poll_url)
            .header("Referer", "https://xui.ptlogin2.qq.com/");
        if !ck_hdr.is_empty() {
            req = req.header("Cookie", ck_hdr);
        }
        let resp = match req.send().await {
            Ok(r) => r,
            Err(e) => {
                return QrPollResult {
                    status: "error".into(),
                    message: format!("轮询扫码状态失败: {e}"),
                    cookie_str: None,
                    nickname: None,
                }
            }
        };
        collect_set_cookies(&resp, &mut self.jar);
        let txt = resp.text().await.unwrap_or_default();

        let re = Regex::new(
            r"ptuiCB\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*\)",
        )
        .unwrap();
        let Some(caps) = re.captures(&txt) else {
            return QrPollResult {
                status: "error".into(),
                message: format!("扫码状态解析异常：{}", txt.chars().take(120).collect::<String>()),
                cookie_str: None,
                nickname: None,
            };
        };
        let code = &caps[1];
        let jump_url = &caps[3];
        let msg = &caps[5];
        let nickname = &caps[6];

        match code {
            "66" => QrPollResult {
                status: "waiting".into(),
                message: "请使用手机 QQ 扫描二维码".into(),
                cookie_str: None,
                nickname: None,
            },
            "67" => QrPollResult {
                status: "scanned".into(),
                message: "已扫码，请在手机 QQ 上点击确认登录".into(),
                cookie_str: None,
                nickname: None,
            },
            "65" => QrPollResult {
                status: "expired".into(),
                message: "二维码已过期，请点击刷新二维码".into(),
                cookie_str: None,
                nickname: None,
            },
            "0" => match self.exchange_cookie(jump_url, nickname).await {
                Ok((cookie_str, final_nick)) => QrPollResult {
                    status: "confirmed".into(),
                    message: "QQ 扫码登录成功".into(),
                    cookie_str: Some(cookie_str),
                    nickname: Some(final_nick),
                },
                Err(err) => QrPollResult {
                    status: "error".into(),
                    message: err,
                    cookie_str: None,
                    nickname: None,
                },
            },
            _ => QrPollResult {
                status: "error".into(),
                message: if msg.is_empty() {
                    format!("扫码状态异常 ({code})")
                } else {
                    msg.to_string()
                },
                cookie_str: None,
                nickname: None,
            },
        }
    }

    async fn exchange_cookie(&mut self, sig_url: &str, nickname: &str) -> Result<(String, String), String> {
        if sig_url.is_empty() {
            return Err("缺少扫码确认回调地址".to_string());
        }
        // Step A: 访问 check_sig（使用不自动跳转客户端逐跳记录 Set-Cookie）
        let mut cur_url = sig_url.to_string();
        for _ in 0..5 {
            let ck = cookie_header_for_url(&self.jar, &cur_url);
            let mut req = self
                .noredirect_client
                .get(&cur_url)
                .header("Referer", "https://xui.ptlogin2.qq.com/");
            if !ck.is_empty() {
                req = req.header("Cookie", ck);
            }
            let r = req.send().await.map_err(|e| format!("校验扫码票据失败：{e}"))?;
            collect_set_cookies(&r, &mut self.jar);
            let loc = r
                .headers()
                .get(reqwest::header::LOCATION)
                .and_then(|v| v.to_str().ok())
                .map(|s| s.to_string());
            let _ = r.bytes().await;
            if let Some(next) = loc {
                cur_url = next;
            } else {
                break;
            }
        }

        // Step B: 取 p_skey 计算 g_tk
        let p_skey = ["graph.qq.com", ""]
            .into_iter()
            .map(|dom| find_cookie(&self.jar, "p_skey", dom))
            .find(|s| !s.is_empty())
            .or_else(|| {
                let s = find_cookie(&self.jar, "skey", "");
                if s.is_empty() { None } else { Some(s) }
            })
            .unwrap_or_default();
        if p_skey.is_empty() {
            return Err("未能获取 QQ 互联会话凭证 (p_skey)".to_string());
        }
        let g_tk = hash33(&p_skey, 5381);

        // Step C: OAuth 2.0 授权截获 302 Location code
        let ui_id = uuid::Uuid::new_v4().to_string().to_uppercase();
        let auth_ms = now_ms().to_string();
        let g_tk_s = g_tk.to_string();
        let form = [
            ("response_type", "code"),
            ("client_id", "100497308"),
            ("redirect_uri", Self::REDIRECT_URI),
            ("scope", "get_user_info,get_app_friends"),
            ("state", "state"),
            ("switch", ""),
            ("from_ptlogin", "1"),
            ("src", "1"),
            ("update_auth", "1"),
            ("openapi", "1010_1030"),
            ("g_tk", &g_tk_s),
            ("auth_time", &auth_ms),
            ("ui", &ui_id),
        ];

        let ck_auth = cookie_header_for_url(&self.jar, Self::AUTHORIZE_URL);
        let mut req_auth = self
            .noredirect_client
            .post(Self::AUTHORIZE_URL)
            .header("Origin", "https://graph.qq.com")
            .header(
                "Referer",
                "https://graph.qq.com/oauth2.0/show?which=Login&display=pc&response_type=code&client_id=100497308",
            )
            .form(&form);
        if !ck_auth.is_empty() {
            req_auth = req_auth.header("Cookie", ck_auth);
        }
        let r_auth = req_auth
            .send()
            .await
            .map_err(|e| format!("请求 QQ 互联授权失败：{e}"))?;
        collect_set_cookies(&r_auth, &mut self.jar);
        let status = r_auth.status().as_u16();
        let location = r_auth
            .headers()
            .get(reqwest::header::LOCATION)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        let body = r_auth.text().await.unwrap_or_default();
        let target = if !location.is_empty() { &location } else { &body };

        let code_re = Regex::new(r"[?&]code=([A-Za-z0-9_-]+)").unwrap();
        let Some(caps) = code_re.captures(target) else {
            return Err(format!(
                "未获取到 OAuth 授权码 (HTTP {status})，请改用手动复制 Cookie 兜底"
            ));
        };
        let oauth_code = caps[1].to_string();

        // Step D: 用授权码换取 musicid & musickey
        let payload = json!({
            "comm": {"g_tk": 5381, "platform": "yqq", "ct": 24, "cv": 0},
            "req": {
                "module": "QQConnectLogin.LoginServer",
                "method": "QQLogin",
                "param": {"code": oauth_code}
            }
        });
        let ck_mu = cookie_header_for_url(&self.jar, Self::MUSICU_URL);
        let mut req_login = self
            .client
            .post(Self::MUSICU_URL)
            .header("Referer", "https://y.qq.com/")
            .header("Origin", "https://y.qq.com")
            .json(&payload);
        if !ck_mu.is_empty() {
            req_login = req_login.header("Cookie", ck_mu);
        }
        let r_login = req_login
            .send()
            .await
            .map_err(|e| format!("换取 QQ 音乐登录态失败：{e}"))?;
        collect_set_cookies(&r_login, &mut self.jar);
        let login_data: Value = r_login.json().await.map_err(|e| format!("{e}"))?;

        let req_blk = &login_data["req"];
        let d = &req_blk["data"];
        if req_blk["code"].as_i64().unwrap_or(0) != 0 && d.is_null() {
            return Err(format!(
                "QQ 音乐登录接口返回异常 (code={})",
                req_blk["code"]
            ));
        }

        let val_str = |v: &Value| -> String {
            v.as_str()
                .map(|s| s.trim().to_string())
                .or_else(|| v.as_u64().map(|n| n.to_string()))
                .unwrap_or_default()
        };

        let mut musicid = val_str(&d["musicid"]);
        if musicid.is_empty() {
            musicid = val_str(&d["str_musicid"]);
        }
        if musicid.is_empty() {
            musicid = val_str(&d["uin"]);
        }
        if musicid.is_empty() {
            musicid = find_cookie(&self.jar, "uin", "qq.com")
                .trim_start_matches(['o', 'O', '0'])
                .to_string();
        }

        let mut musickey = val_str(&d["musickey"]);
        if musickey.is_empty() {
            musickey = val_str(&d["qm_keyst"]);
        }
        if musickey.is_empty() {
            musickey = val_str(&d["qqmusic_key"]);
        }
        if musickey.is_empty() {
            musickey = find_cookie(&self.jar, "qqmusic_key", "qq.com");
        }
        if musickey.is_empty() {
            musickey = find_cookie(&self.jar, "qm_keyst", "qq.com");
        }

        if musicid.is_empty() || musickey.is_empty() {
            return Err("QQ 登录接口未返回完整 musicid/musickey，请检查账号或改用手动复制 Cookie".to_string());
        }

        let mut parts = vec![
            format!("uin={musicid}"),
            format!("qqmusic_key={musickey}"),
            format!("qm_keyst={musickey}"),
            "tmeLoginType=2".to_string(),
        ];
        for (field, ck_name) in [
            ("encryptUin", "euin"),
            ("openid", "psrf_qqopenid"),
            ("unionid", "psrf_qqunionid"),
            ("refresh_key", "psrf_qqrefresh_token"),
        ] {
            let v = val_str(&d[field]);
            if !v.is_empty() {
                parts.push(format!("{ck_name}={v}"));
            }
        }
        let final_nick = val_str(&d["nick"]);
        let nick = if final_nick.is_empty() {
            nickname.trim().to_string()
        } else {
            final_nick
        };
        Ok((parts.join("; "), nick))
    }
}

// ----------------- 2. 微信开放平台扫码会话 ----------------- //

pub struct WeChatQrSession {
    client: Client,
    jar: HashMap<(String, String), String>,
    uuid: String,
    last_code: String,
}

impl WeChatQrSession {
    const WX_APPID: &'static str = "wx48db31d50e334801";
    const QRCONNECT_URL: &'static str = "https://open.weixin.qq.com/connect/qrconnect?appid=wx48db31d50e334801&redirect_uri=https%3A%2F%2Fy.qq.com%2Fportal%2Fwx_redirect.html%3Flogin_type%3D2%26surl%3Dhttps%3A%2F%2Fy.qq.com%2F&response_type=code&scope=snsapi_login&state=STATE";
    const MUSICU_URL: &'static str = "https://u.y.qq.com/cgi-bin/musicu.fcg";

    pub fn new() -> Self {
        let client = Client::builder()
            .user_agent(UA_DESKTOP)
            .timeout(Duration::from_secs(10))
            .build()
            .unwrap_or_else(|_| Client::new());
        Self {
            client,
            jar: HashMap::new(),
            uuid: String::new(),
            last_code: String::new(),
        }
    }

    pub async fn fetch_qr(&mut self) -> Result<Vec<u8>, String> {
        self.jar.clear();
        self.uuid.clear();
        self.last_code.clear();

        let r1 = self
            .client
            .get(Self::QRCONNECT_URL)
            .header("Referer", "https://y.qq.com/")
            .send()
            .await
            .map_err(|e| format!("请求微信开放平台失败: {e}"))?;
        collect_set_cookies(&r1, &mut self.jar);
        let html_txt = r1.text().await.unwrap_or_default();

        let re = Regex::new(r"/connect/qrcode/([A-Za-z0-9_-]+)").unwrap();
        let Some(caps) = re.captures(&html_txt) else {
            return Err("未能从微信开放平台获取到登录二维码 UUID".to_string());
        };
        self.uuid = caps[1].to_string();

        let img_url = format!("https://open.weixin.qq.com/connect/qrcode/{}", self.uuid);
        let r2 = self
            .client
            .get(&img_url)
            .header("Referer", "https://open.weixin.qq.com/")
            .send()
            .await
            .map_err(|e| format!("拉取微信二维码失败: {e}"))?;
        let img_bytes = r2.bytes().await.map_err(|e| format!("{e}"))?.to_vec();
        if img_bytes.len() < 1000 {
            return Err("未能获取到有效的微信登录二维码图片".to_string());
        }
        Ok(img_bytes)
    }

    pub async fn poll(&mut self) -> QrPollResult {
        if self.uuid.is_empty() {
            return QrPollResult {
                status: "error".into(),
                message: "微信扫码会话未初始化，请刷新二维码".into(),
                cookie_str: None,
                nickname: None,
            };
        }
        let last_part = if self.last_code.is_empty() {
            String::new()
        } else {
            format!("&last={}", self.last_code)
        };
        let lp_url = format!(
            "https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid={}{}&_={}",
            self.uuid,
            last_part,
            now_ms()
        );
        let resp = match self
            .client
            .get(&lp_url)
            .header("Referer", "https://open.weixin.qq.com/")
            .timeout(Duration::from_millis(3500))
            .send()
            .await
        {
            Ok(r) => r,
            Err(e) => {
                if e.is_timeout() {
                    let is_scanned = self.last_code == "404";
                    return QrPollResult {
                        status: if is_scanned { "scanned" } else { "waiting" }.into(),
                        message: if is_scanned {
                            "已扫码，请在手机微信上点击确认登录"
                        } else {
                            "请使用手机微信扫描二维码"
                        }
                        .into(),
                        cookie_str: None,
                        nickname: None,
                    };
                }
                return QrPollResult {
                    status: "error".into(),
                    message: format!("微信轮询连接异常: {e}"),
                    cookie_str: None,
                    nickname: None,
                };
            }
        };

        let txt = resp.text().await.unwrap_or_default();
        let re_err = Regex::new(r"window\.wx_errcode\s*=\s*(\d+)").unwrap();
        let re_code = Regex::new(r"window\.wx_code\s*=\s*'([^']*)'").unwrap();
        let errcode = re_err
            .captures(&txt)
            .map(|c| c[1].to_string())
            .unwrap_or_default();
        let wx_code = re_code
            .captures(&txt)
            .map(|c| c[1].to_string())
            .unwrap_or_default();

        match errcode.as_str() {
            "408" => QrPollResult {
                status: "waiting".into(),
                message: "请使用手机微信扫描二维码".into(),
                cookie_str: None,
                nickname: None,
            },
            "404" => {
                self.last_code = "404".to_string();
                QrPollResult {
                    status: "scanned".into(),
                    message: "已扫码，请在手机微信上点击确认登录".into(),
                    cookie_str: None,
                    nickname: None,
                }
            }
            "402" => QrPollResult {
                status: "expired".into(),
                message: "二维码已过期，请点击刷新二维码".into(),
                cookie_str: None,
                nickname: None,
            },
            "403" => QrPollResult {
                status: "error".into(),
                message: "已取消微信授权，请点击刷新重试".into(),
                cookie_str: None,
                nickname: None,
            },
            "405" if !wx_code.is_empty() => match self.exchange_cookie(&wx_code).await {
                Ok((cookie_str, nick)) => QrPollResult {
                    status: "confirmed".into(),
                    message: "微信扫码登录成功".into(),
                    cookie_str: Some(cookie_str),
                    nickname: Some(nick),
                },
                Err(err) => QrPollResult {
                    status: "error".into(),
                    message: err,
                    cookie_str: None,
                    nickname: None,
                },
            },
            _ => QrPollResult {
                status: "error".into(),
                message: format!(
                    "微信扫码状态异常 ({})",
                    if errcode.is_empty() {
                        txt.chars().take(60).collect::<String>()
                    } else {
                        errcode
                    }
                ),
                cookie_str: None,
                nickname: None,
            },
        }
    }

    async fn exchange_cookie(&mut self, wx_code: &str) -> Result<(String, String), String> {
        let payload = json!({
            "comm": {"tmeLoginType": "1", "ct": 24, "cv": 0, "platform": "yqq"},
            "req": {
                "module": "music.login.LoginServer",
                "method": "Login",
                "param": {"code": wx_code, "strAppid": Self::WX_APPID}
            }
        });
        let resp = self
            .client
            .post(Self::MUSICU_URL)
            .header("Referer", "https://y.qq.com/")
            .header("Origin", "https://y.qq.com")
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("换取 QQ 音乐微信登录态失败：{e}"))?;
        collect_set_cookies(&resp, &mut self.jar);
        let login_data: Value = resp.json().await.map_err(|e| format!("{e}"))?;

        let req_blk = &login_data["req"];
        let d = &req_blk["data"];
        if req_blk["code"].as_i64().unwrap_or(0) != 0 && d.is_null() {
            return Err(format!(
                "QQ 音乐微信登录返回异常 (code={})",
                req_blk["code"]
            ));
        }

        let val_str = |v: &Value| -> String {
            v.as_str()
                .map(|s| s.trim().to_string())
                .or_else(|| v.as_u64().map(|n| n.to_string()))
                .unwrap_or_default()
        };

        let mut musicid = val_str(&d["musicid"]);
        if musicid.is_empty() {
            musicid = val_str(&d["str_musicid"]);
        }
        if musicid.is_empty() {
            musicid = val_str(&d["uin"]);
        }
        if musicid.is_empty() {
            musicid = find_cookie(&self.jar, "wxuin", "qq.com");
        }
        if musicid.is_empty() {
            musicid = find_cookie(&self.jar, "uin", "qq.com")
                .trim_start_matches(['o', 'O', '0'])
                .to_string();
        }

        let mut musickey = val_str(&d["musickey"]);
        if musickey.is_empty() {
            musickey = val_str(&d["qm_keyst"]);
        }
        if musickey.is_empty() {
            musickey = val_str(&d["qqmusic_key"]);
        }
        if musickey.is_empty() {
            musickey = find_cookie(&self.jar, "qqmusic_key", "qq.com");
        }
        if musickey.is_empty() {
            musickey = find_cookie(&self.jar, "qm_keyst", "qq.com");
        }

        if musicid.is_empty() || musickey.is_empty() {
            return Err("微信登录未返回完整 musicid/musickey，请重试或改用手动复制 Cookie".to_string());
        }

        let mut parts = vec![
            format!("uin={musicid}"),
            format!("wxuin={musicid}"),
            format!("qqmusic_key={musickey}"),
            format!("qm_keyst={musickey}"),
            "tmeLoginType=1".to_string(),
        ];
        for (field, ck_name) in [
            ("encryptUin", "euin"),
            ("openid", "wxopenid"),
            ("unionid", "wxunionid"),
            ("refresh_key", "wxrefresh_token"),
        ] {
            let v = val_str(&d[field]);
            if !v.is_empty() {
                parts.push(format!("{ck_name}={v}"));
            }
        }
        Ok((parts.join("; "), val_str(&d["nick"])))
    }
}

// ----------------- 3. QQ 音乐 App 扫码（MQTT 5.0 over WebSocket） ----------------- //

fn mqtt_encode_varint(mut x: usize) -> Vec<u8> {
    let mut out = Vec::new();
    loop {
        let mut b = (x % 128) as u8;
        x /= 128;
        if x > 0 {
            b |= 0x80;
        }
        out.push(b);
        if x == 0 {
            break;
        }
    }
    out
}

fn mqtt_decode_varint(buf: &[u8], mut offset: usize) -> Result<(usize, usize), String> {
    let mut val = 0usize;
    let mut mult = 1usize;
    while offset < buf.len() {
        let b = buf[offset];
        offset += 1;
        val += ((b & 0x7F) as usize) * mult;
        if (b & 0x80) == 0 {
            return Ok((val, offset));
        }
        mult = mult.saturating_mul(128);
        if mult > 128usize.pow(4) {
            return Err("Malformed MQTT varint".to_string());
        }
    }
    Err("Truncated MQTT varint".to_string())
}

fn mqtt_encode_str(s: &str) -> Vec<u8> {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(2 + b.len());
    out.extend_from_slice(&(b.len() as u16).to_be_bytes());
    out.extend_from_slice(b);
    out
}

fn mqtt_encode_user_prop(k: &str, v: &str) -> Vec<u8> {
    let mut out = vec![0x26];
    out.extend_from_slice(&mqtt_encode_str(k));
    out.extend_from_slice(&mqtt_encode_str(v));
    out
}

fn mqtt_parse_publish(pkt: &[u8]) -> (String, HashMap<String, String>, Vec<u8>) {
    if pkt.is_empty() || (pkt[0] & 0xF0) != 0x30 {
        return (String::new(), HashMap::new(), Vec::new());
    }
    let qos = (pkt[0] >> 1) & 0x03;
    let Ok((_, mut pos)) = mqtt_decode_varint(pkt, 1) else {
        return (String::new(), HashMap::new(), Vec::new());
    };
    if pos + 2 > pkt.len() {
        return (String::new(), HashMap::new(), Vec::new());
    }
    let topic_len = u16::from_be_bytes([pkt[pos], pkt[pos + 1]]) as usize;
    pos += 2;
    if pos + topic_len > pkt.len() {
        return (String::new(), HashMap::new(), Vec::new());
    }
    let topic = String::from_utf8_lossy(&pkt[pos..pos + topic_len]).to_string();
    pos += topic_len;
    if qos > 0 {
        pos = pos.saturating_add(2);
    }
    let Ok((props_len, new_pos)) = mqtt_decode_varint(pkt, pos) else {
        return (topic, HashMap::new(), Vec::new());
    };
    pos = new_pos;
    let props_end = pkt.len().min(pos + props_len);
    let mut user_props = HashMap::new();

    while pos < props_end {
        let Ok((pid, np)) = mqtt_decode_varint(pkt, pos) else { break };
        pos = np;
        match pid {
            0x26 => {
                if pos + 2 > props_end { break; }
                let kl = u16::from_be_bytes([pkt[pos], pkt[pos + 1]]) as usize;
                pos += 2;
                if pos + kl > props_end { break; }
                let k = String::from_utf8_lossy(&pkt[pos..pos + kl]).to_string();
                pos += kl;
                if pos + 2 > props_end { break; }
                let vl = u16::from_be_bytes([pkt[pos], pkt[pos + 1]]) as usize;
                pos += 2;
                if pos + vl > props_end { break; }
                let v = String::from_utf8_lossy(&pkt[pos..pos + vl]).to_string();
                pos += vl;
                user_props.insert(k, v);
            }
            0x01 | 0x17 | 0x19 | 0x24 | 0x25 | 0x28 | 0x29 | 0x2A => pos += 1,
            0x13 | 0x21 | 0x22 | 0x23 => pos += 2,
            0x02 | 0x11 | 0x18 | 0x27 => pos += 4,
            0x0B => {
                let Ok((_, np2)) = mqtt_decode_varint(pkt, pos) else { break };
                pos = np2;
            }
            0x03 | 0x08 | 0x09 | 0x12 | 0x15 | 0x16 | 0x1A | 0x1C | 0x1F => {
                if pos + 2 > props_end { break; }
                let slen = u16::from_be_bytes([pkt[pos], pkt[pos + 1]]) as usize;
                pos += 2 + slen;
            }
            _ => break,
        }
    }
    let body = if props_end < pkt.len() {
        pkt[props_end..].to_vec()
    } else {
        Vec::new()
    };
    (topic, user_props, body)
}

pub struct QqMusicAppQrSession {
    client: Client,
    ws: Option<WebSocketStream<MaybeTlsStream<TcpStream>>>,
    qrcode_id: String,
    expire_at: f64,
    last_ping: f64,
}

impl QqMusicAppQrSession {
    const MUSICU_URL: &'static str = "https://u.y.qq.com/cgi-bin/musicu.fcg";
    const WS_URL: &'static str = "wss://mu.y.qq.com/ws/handshake";

    pub fn new() -> Self {
        let client = Client::builder()
            .user_agent(UA_DESKTOP)
            .timeout(Duration::from_secs(10))
            .build()
            .unwrap_or_else(|_| Client::new());
        Self {
            client,
            ws: None,
            qrcode_id: String::new(),
            expire_at: 0.0,
            last_ping: 0.0,
        }
    }

    pub async fn close(&mut self) {
        if let Some(mut ws) = self.ws.take() {
            let _ = ws.close(None).await;
        }
    }

    async fn connect_mqtt_ws(&self, qrcode_id: &str) -> Result<WebSocketStream<MaybeTlsStream<TcpStream>>, String> {
        let mut last_code: i32 = -1;
        for attempt in 0..10 {
            let mut req = Self::WS_URL
                .into_client_request()
                .map_err(|e| format!("构建 WS 请求失败: {e}"))?;
            req.headers_mut().insert(
                "Sec-WebSocket-Protocol",
                "mqtt".parse().unwrap(),
            );
            req.headers_mut().insert(
                "Origin",
                "https://y.qq.com".parse().unwrap(),
            );

            let (mut ws, _) = tokio::time::timeout(Duration::from_secs(8), connect_async(req))
                .await
                .map_err(|_| "连接 QQ 音乐推送通道超时".to_string())?
                .map_err(|e| format!("连接 QQ 音乐推送通道失败: {e}"))?;

            // MQTT 5.0 CONNECT
            let mut conn_props = vec![0x15];
            conn_props.extend_from_slice(&mqtt_encode_str("pass"));
            conn_props.extend_from_slice(&mqtt_encode_user_prop("tmeAppID", "qqmusic"));
            conn_props.extend_from_slice(&mqtt_encode_user_prop("business", "management"));
            conn_props.extend_from_slice(&mqtt_encode_user_prop("hashTag", qrcode_id));
            conn_props.extend_from_slice(&mqtt_encode_user_prop("clientTag", "management.user"));
            conn_props.extend_from_slice(&mqtt_encode_user_prop("userID", qrcode_id));

            let mut conn_vh = mqtt_encode_str("MQTT");
            conn_vh.extend_from_slice(&[5, 0x02]);
            conn_vh.extend_from_slice(&45u16.to_be_bytes());
            conn_vh.extend_from_slice(&mqtt_encode_varint(conn_props.len()));
            conn_vh.extend_from_slice(&conn_props);
            let conn_pay = mqtt_encode_str("");

            let mut pkt_conn = vec![0x10];
            pkt_conn.extend_from_slice(&mqtt_encode_varint(conn_vh.len() + conn_pay.len()));
            pkt_conn.extend_from_slice(&conn_vh);
            pkt_conn.extend_from_slice(&conn_pay);

            ws.send(Message::Binary(pkt_conn.into()))
                .await
                .map_err(|e| format!("发送 MQTT CONNECT 失败: {e}"))?;

            let Some(Ok(Message::Binary(connack))) = tokio::time::timeout(Duration::from_secs(8), ws.next())
                .await
                .ok()
                .flatten()
            else {
                return Err("等待 MQTT CONNACK 超时".to_string());
            };
            let code = connack.get(3).copied().map(|b| b as i32).unwrap_or(-1);
            if connack.len() >= 4 && (connack[0] & 0xF0) == 0x20 && code == 0x00 {
                let topic = format!("management.qrcode_login/{qrcode_id}");
                let mut sub_props = mqtt_encode_user_prop("authorization", "tmelogin");
                sub_props.extend_from_slice(&mqtt_encode_user_prop("pubsub", "unicast"));
                let mut sub_vh = 1u16.to_be_bytes().to_vec();
                sub_vh.extend_from_slice(&mqtt_encode_varint(sub_props.len()));
                sub_vh.extend_from_slice(&sub_props);
                let mut sub_pay = mqtt_encode_str(&topic);
                sub_pay.push(0x00);

                let mut pkt_sub = vec![0x82];
                pkt_sub.extend_from_slice(&mqtt_encode_varint(sub_vh.len() + sub_pay.len()));
                pkt_sub.extend_from_slice(&sub_vh);
                pkt_sub.extend_from_slice(&sub_pay);

                ws.send(Message::Binary(pkt_sub.into()))
                    .await
                    .map_err(|e| format!("发送 MQTT SUBSCRIBE 失败: {e}"))?;

                let Some(Ok(Message::Binary(suback))) = tokio::time::timeout(Duration::from_secs(8), ws.next())
                    .await
                    .ok()
                    .flatten()
                else {
                    return Err("等待 MQTT SUBACK 超时".to_string());
                };
                if suback.len() < 5 || (suback[0] & 0xF0) != 0x90 || *suback.last().unwrap_or(&1) != 0x00 {
                    return Err("订阅 QQ 音乐扫码结果通道失败".to_string());
                }
                return Ok(ws);
            }

            last_code = code;
            let _ = ws.close(None).await;
            if (code == 156 || code == 157) && attempt < 9 {
                tokio::time::sleep(Duration::from_millis(80)).await;
                continue;
            }
            return Err(format!("MQTT 握手被拒绝 (code={code})"));
        }
        Err(format!("MQTT 节点路由重试后仍失败 (code={last_code})"))
    }

    pub async fn fetch_qr(&mut self) -> Result<Vec<u8>, String> {
        self.close().await;
        let payload = json!({
            "comm": {"ct": 23, "cv": 0},
            "req_0": {
                "module": "music.login.LoginServer",
                "method": "CreateQRCode",
                "param": {"tmeAppID": "qqmusic", "ct": 11, "cv": 14090008}
            }
        });
        let data: Value = self
            .client
            .post(Self::MUSICU_URL)
            .header("Referer", "https://y.qq.com/")
            .header("Origin", "https://y.qq.com")
            .json(&payload)
            .send()
            .await
            .map_err(|e| format!("获取 QQ 音乐二维码失败: {e}"))?
            .json()
            .await
            .map_err(|e| format!("{e}"))?;

        let qdata = &data["req_0"]["data"];
        let qrcode_id = qdata["qrcodeID"].as_str().unwrap_or("").trim().to_string();
        let mut qr_b64 = qdata["qrcode"].as_str().unwrap_or("").trim();
        if let Some((_, rhs)) = qr_b64.split_once(',') {
            qr_b64 = rhs;
        }
        if qrcode_id.is_empty() || qr_b64.is_empty() {
            return Err("未能从 QQ 音乐服务端获取到登录二维码".to_string());
        }
        let png_bytes = base64::engine::general_purpose::STANDARD
            .decode(qr_b64)
            .map_err(|e| format!("二维码解码失败: {e}"))?;
        if !png_bytes.starts_with(b"\x89PNG") {
            return Err("QQ 音乐返回的二维码图像格式异常".to_string());
        }

        let ws = self.connect_mqtt_ws(&qrcode_id).await?;
        self.ws = Some(ws);
        self.qrcode_id = qrcode_id;
        let expires_in = qdata["expiresIn"].as_u64().unwrap_or(300).clamp(60, 600);
        self.expire_at = now_secs() + expires_in as f64;
        self.last_ping = now_secs();
        Ok(png_bytes)
    }

    async fn exchange_temp_cookies(&self, raw_kv: &HashMap<String, String>) -> Result<(String, String), String> {
        let temp_key = raw_kv
            .get("qqmusic_key")
            .or_else(|| raw_kv.get("qm_keyst"))
            .or_else(|| raw_kv.get("musickey"))
            .map(|s| s.trim())
            .unwrap_or("");
        let uin_str = raw_kv
            .get("qqmusic_uin")
            .or_else(|| raw_kv.get("uin"))
            .or_else(|| raw_kv.get("musicid"))
            .or_else(|| raw_kv.get("str_musicid"))
            .map(|s| s.trim())
            .unwrap_or("");
        let qrcode_id = raw_kv
            .get("qrcode_id")
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .unwrap_or(&self.qrcode_id);
        let login_type = raw_kv
            .get("tmeLoginType")
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .unwrap_or("2");
        let expires_in: u64 = raw_kv
            .get("qqmusic_key_expiresIn")
            .and_then(|s| s.parse().ok())
            .unwrap_or(0);

        if (temp_key.starts_with("Q_H_L_") || temp_key.starts_with("W_X_"))
            && (expires_in == 0 || expires_in > 600)
        {
            let ck = raw_kv
                .iter()
                .map(|(k, v)| format!("{k}={v}"))
                .collect::<Vec<_>>()
                .join("; ");
            return Ok((ck, String::new()));
        }

        let num_uin: u64 = uin_str.parse().unwrap_or(0);
        let attempts = [
            json!({"tmeAppID": "qqmusic", "tmeLoginType": 6, "ct": 11, "cv": 14090008, "v": 14090008}),
            json!({"tmeAppID": "qqmusic", "tmeLoginType": 6, "ct": 19, "cv": 1900}),
        ];

        let mut last_code: i64 = -1;
        let mut last_err = String::new();
        for comm in attempts {
            let payload = json!({
                "comm": comm,
                "req": {
                    "module": "music.login.LoginServer",
                    "method": "Login",
                    "param": {
                        "musicid": num_uin,
                        "qrCodeID": qrcode_id,
                        "token": temp_key
                    }
                }
            });
            let resp = match self
                .client
                .post(Self::MUSICU_URL)
                .header("Referer", "https://y.qq.com/")
                .header("Origin", "https://y.qq.com")
                .json(&payload)
                .send()
                .await
            {
                Ok(r) => r,
                Err(e) => {
                    last_err = format!("{e}");
                    continue;
                }
            };
            let mut resp_jar = HashMap::new();
            collect_set_cookies(&resp, &mut resp_jar);
            let Ok(res) = resp.json::<Value>().await else {
                continue;
            };

            let req_blk = &res["req"];
            last_code = req_blk["code"].as_i64().unwrap_or(-1);
            let d = &req_blk["data"];
            last_err = d["errMsg"]
                .as_str()
                .or_else(|| d["errtip"].as_str())
                .unwrap_or("")
                .to_string();

            let val_str = |v: &Value| -> String {
                v.as_str()
                    .map(|s| s.trim().to_string())
                    .or_else(|| v.as_u64().map(|n| n.to_string()))
                    .unwrap_or_default()
            };

            let mut new_uin = val_str(&d["musicid"]);
            if new_uin.is_empty() { new_uin = val_str(&d["str_musicid"]); }
            if new_uin.is_empty() { new_uin = val_str(&d["uin"]); }
            if new_uin.is_empty() { new_uin = find_cookie(&resp_jar, "uin", "qq.com"); }
            if new_uin.is_empty() { new_uin = find_cookie(&resp_jar, "qqmusic_uin", "qq.com"); }
            if new_uin.is_empty() { new_uin = uin_str.to_string(); }

            let mut new_key = val_str(&d["musickey"]);
            if new_key.is_empty() { new_key = val_str(&d["qm_keyst"]); }
            if new_key.is_empty() { new_key = val_str(&d["qqmusic_key"]); }
            if new_key.is_empty() { new_key = find_cookie(&resp_jar, "qqmusic_key", "qq.com"); }
            if new_key.is_empty() { new_key = find_cookie(&resp_jar, "qm_keyst", "qq.com"); }

            if last_code == 0
                && !new_key.is_empty()
                && (new_key != temp_key || new_key.starts_with("Q_H_L_") || new_key.starts_with("W_X_"))
            {
                let mut out_kv: HashMap<String, String> = raw_kv
                    .iter()
                    .filter(|(k, _)| !matches!(k.as_str(), "qqmusic_key_expiresIn" | "qqmusic_key_at" | "qrcode_id"))
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect();
                let mut final_lt = val_str(&d["loginType"]);
                if final_lt.is_empty() {
                    final_lt = login_type.to_string();
                }
                out_kv.insert("uin".into(), new_uin.clone());
                out_kv.insert("qqmusic_uin".into(), new_uin);
                out_kv.insert("qqmusic_key".into(), new_key.clone());
                out_kv.insert("qm_keyst".into(), new_key);
                out_kv.insert("tmeLoginType".into(), final_lt);
                for (field, ck_name) in [
                    ("encryptUin", "euin"),
                    ("openid", "psrf_qqopenid"),
                    ("unionid", "psrf_qqunionid"),
                    ("refresh_key", "psrf_qqrefresh_token"),
                ] {
                    let v = val_str(&d[field]);
                    if !v.is_empty() {
                        out_kv.insert(ck_name.into(), v);
                    }
                }
                let final_cookie = out_kv
                    .into_iter()
                    .filter(|(_, v)| !v.is_empty())
                    .map(|(k, v)| format!("{k}={v}"))
                    .collect::<Vec<_>>()
                    .join("; ");
                return Ok((final_cookie, val_str(&d["nick"])));
            }
        }
        let suffix = if last_err.is_empty() {
            String::new()
        } else {
            format!(", {last_err}")
        };
        Err(format!(
            "临时扫码凭据换取正式登录态失败 (code={last_code}{suffix})，请点击刷新二维码重扫"
        ))
    }

    pub async fn poll(&mut self) -> QrPollResult {
        if self.ws.is_none() {
            return QrPollResult {
                status: "error".into(),
                message: "扫码连接已关闭，请点击刷新二维码".into(),
                cookie_str: None,
                nickname: None,
            };
        }
        if now_secs() >= self.expire_at {
            self.close().await;
            return QrPollResult {
                status: "expired".into(),
                message: "二维码已过期，请点击刷新二维码".into(),
                cookie_str: None,
                nickname: None,
            };
        }
        if now_secs() - self.last_ping >= 25.0 {
            if let Some(ws) = &mut self.ws {
                if ws.send(Message::Binary(vec![0xC0, 0x00].into())).await.is_err() {
                    self.close().await;
                    return QrPollResult {
                        status: "expired".into(),
                        message: "扫码连接已断开，请点击刷新二维码".into(),
                        cookie_str: None,
                        nickname: None,
                    };
                }
                self.last_ping = now_secs();
            }
        }

        let msg_opt = if let Some(ws) = &mut self.ws {
            tokio::time::timeout(Duration::from_millis(900), ws.next()).await
        } else {
            return QrPollResult {
                status: "waiting".into(),
                message: String::new(),
                cookie_str: None,
                nickname: None,
            };
        };

        let msg = match msg_opt {
            Err(_) => {
                return QrPollResult {
                    status: "waiting".into(),
                    message: String::new(),
                    cookie_str: None,
                    nickname: None,
                }
            }
            Ok(Some(Ok(m))) => m,
            Ok(Some(Err(_))) | Ok(None) => {
                self.close().await;
                return QrPollResult {
                    status: "expired".into(),
                    message: "扫码连接已断开，请点击刷新二维码".into(),
                    cookie_str: None,
                    nickname: None,
                };
            }
        };

        let payload: Vec<u8> = match msg {
            Message::Binary(b) => b.to_vec(),
            Message::Close(_) => {
                self.close().await;
                return QrPollResult {
                    status: "expired".into(),
                    message: "扫码连接已关闭，请点击刷新二维码".into(),
                    cookie_str: None,
                    nickname: None,
                };
            }
            Message::Ping(p) => {
                if let Some(ws) = &mut self.ws {
                    let _ = ws.send(Message::Pong(p)).await;
                }
                return QrPollResult {
                    status: "waiting".into(),
                    message: String::new(),
                    cookie_str: None,
                    nickname: None,
                };
            }
            _ => {
                return QrPollResult {
                    status: "waiting".into(),
                    message: String::new(),
                    cookie_str: None,
                    nickname: None,
                }
            }
        };

        if !payload.is_empty() && (payload[0] & 0xF0) == 0x30 {
            let (_topic, user_props, msg_bytes) = mqtt_parse_publish(&payload);
            let ev_type = user_props.get("type").map(|s| s.trim()).unwrap_or("");
            let body: Value = serde_json::from_slice(&msg_bytes).unwrap_or(Value::Null);

            if ev_type == "scanned" {
                if let Some(exp) = body["expiresIn"].as_f64() {
                    if exp > 0.0 {
                        self.expire_at = now_secs() + exp;
                    }
                }
                let app_name = body["appName"].as_str().unwrap_or("QQ音乐").trim();
                return QrPollResult {
                    status: "scanned".into(),
                    message: format!("已使用 {app_name} 扫码，请在手机上点击确认登录"),
                    cookie_str: None,
                    nickname: None,
                };
            }

            if ev_type == "cookies" {
                let mut raw_kv: HashMap<String, String> = HashMap::new();
                if let Some(obj) = body["cookies"].as_object() {
                    for (k, v) in obj {
                        let val_opt = if let Some(inner) = v.get("value") {
                            inner.as_str().map(|s| s.to_string()).or_else(|| inner.as_u64().map(|n| n.to_string()))
                        } else {
                            v.as_str().map(|s| s.to_string()).or_else(|| v.as_u64().map(|n| n.to_string()))
                        };
                        if let Some(vs) = val_opt {
                            let vt = vs.trim();
                            if !vt.is_empty() {
                                raw_kv.insert(k.trim().to_string(), vt.to_string());
                            }
                        }
                    }
                }
                if !raw_kv.contains_key("uin") {
                    for alias in ["qqmusic_uin", "musicid", "str_musicid", "wxuin", "p_uin", "o_cookie"] {
                        if let Some(v) = raw_kv.get(alias).cloned() {
                            raw_kv.insert("uin".into(), v);
                            break;
                        }
                    }
                }
                let key_val = raw_kv
                    .get("qqmusic_key")
                    .or_else(|| raw_kv.get("qm_keyst"))
                    .or_else(|| raw_kv.get("musickey"))
                    .cloned()
                    .unwrap_or_default();
                if !key_val.is_empty() {
                    raw_kv.entry("qqmusic_key".into()).or_insert_with(|| key_val.clone());
                    raw_kv.entry("qm_keyst".into()).or_insert(key_val);
                }

                let ck_str = raw_kv
                    .iter()
                    .map(|(k, v)| format!("{k}={v}"))
                    .collect::<Vec<_>>()
                    .join("; ");
                let parsed = parse_qq_cookie(&ck_str);
                self.close().await;
                if !parsed.has_auth {
                    return QrPollResult {
                        status: "error".into(),
                        message: "扫码返回字段未识别，请刷新重试".into(),
                        cookie_str: None,
                        nickname: None,
                    };
                }
                match self.exchange_temp_cookies(&raw_kv).await {
                    Ok((final_cookie, nick)) => {
                        return QrPollResult {
                            status: "confirmed".into(),
                            message: "QQ 音乐扫码登录成功，正在校验会员权限...".into(),
                            cookie_str: Some(final_cookie),
                            nickname: Some(nick),
                        }
                    }
                    Err(err) => {
                        return QrPollResult {
                            status: "error".into(),
                            message: err,
                            cookie_str: None,
                            nickname: None,
                        }
                    }
                }
            }

            if ev_type == "canceled" {
                return QrPollResult {
                    status: "error".into(),
                    message: "你已在手机上取消登录，请重新扫码或刷新".into(),
                    cookie_str: None,
                    nickname: None,
                };
            }
            if ev_type == "loginFailed" {
                self.close().await;
                return QrPollResult {
                    status: "error".into(),
                    message: "扫码登录失败，请点击刷新二维码重试".into(),
                    cookie_str: None,
                    nickname: None,
                };
            }
        }

        QrPollResult {
            status: "waiting".into(),
            message: String::new(),
            cookie_str: None,
            nickname: None,
        }
    }
}

pub enum QrSessionKind {
    Qq(QqWebQrSession),
    Wechat(WeChatQrSession),
    QqMusicApp(QqMusicAppQrSession),
}

static QR_SESSIONS: OnceLock<Mutex<HashMap<String, Arc<Mutex<QrSessionKind>>>>> = OnceLock::new();

fn session_store() -> &'static Mutex<HashMap<String, Arc<Mutex<QrSessionKind>>>> {
    QR_SESSIONS.get_or_init(|| Mutex::new(HashMap::new()))
}

pub async fn start_qr_session(provider: &str) -> Result<QrStartResult, String> {
    let mut sess = match provider {
        "qq" => QrSessionKind::Qq(QqWebQrSession::new()),
        "wechat" => QrSessionKind::Wechat(WeChatQrSession::new()),
        _ => QrSessionKind::QqMusicApp(QqMusicAppQrSession::new()),
    };
    let png = match &mut sess {
        QrSessionKind::Qq(s) => s.fetch_qr().await?,
        QrSessionKind::Wechat(s) => s.fetch_qr().await?,
        QrSessionKind::QqMusicApp(s) => s.fetch_qr().await?,
    };
    let b64 = base64::engine::general_purpose::STANDARD.encode(png);
    let sid = uuid::Uuid::new_v4().simple().to_string();
    let msg = match provider {
        "qq" => "请使用手机 QQ 扫描二维码",
        "wechat" => "请使用手机微信扫描二维码",
        _ => "请使用「QQ 音乐 App → 我的 → 扫一扫」扫码",
    }
    .to_string();

    {
        let mut store = session_store().lock().await;
        if store.len() > 8 {
            store.clear();
        }
        store.insert(sid.clone(), Arc::new(Mutex::new(sess)));
    }

    Ok(QrStartResult {
        session_id: sid,
        provider: provider.to_string(),
        qr_data_url: format!("data:image/png;base64,{b64}"),
        message: msg,
    })
}

pub async fn poll_qr_session(session_id: &str) -> QrPollResult {
    let sess_opt = {
        let store = session_store().lock().await;
        store.get(session_id).cloned()
    };
    let Some(sess_arc) = sess_opt else {
        return QrPollResult {
            status: "error".into(),
            message: "扫码会话已失效，请点击刷新二维码".into(),
            cookie_str: None,
            nickname: None,
        };
    };
    let mut sess = sess_arc.lock().await;
    match &mut *sess {
        QrSessionKind::Qq(s) => s.poll().await,
        QrSessionKind::Wechat(s) => s.poll().await,
        QrSessionKind::QqMusicApp(s) => s.poll().await,
    }
}

pub async fn cancel_qr_session(session_id: &str) {
    let removed = {
        let mut store = session_store().lock().await;
        store.remove(session_id)
    };
    if let Some(sess_arc) = removed {
        let mut sess = sess_arc.lock().await;
        if let QrSessionKind::QqMusicApp(s) = &mut *sess {
            s.close().await;
        }
    }
}
