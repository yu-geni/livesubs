//! The subtitles on show: confirmed lines, and at most one line still being spoken.

/// `time` is the line's HH:mm; `show_time` is false while it is the same minute as the line
/// above, so the transcript gets one stamp per minute. Interim lines carry no stamp at all.
pub struct Item { pub uid: u64, pub conn: u32, pub id: i32, pub ja: String, pub en: String, pub dim: bool,
                  pub time: String, pub show_time: bool }

/// One row of the 目次 outline. `seg` is the line it starts at, `k` its number on this connection.
pub struct Topic { pub conn: u32, pub k: i32, pub seg: i32, pub title: String, pub summary: String, pub time: String }

pub const MAX_ITEMS: usize = 5000;
/// The connection lines read back from a history file belong to: no live one ever gets it.
pub const RESTORED: u32 = u32::MAX;

/// What a history file holds, in its order: a line (HH:MM:SS, Japanese, English, a rewrite of an
/// earlier line) or a 目次 entry (HH:MM, title, summary).
#[derive(Debug, PartialEq)]
pub enum Saved { Line(String, String, String, bool), Topic(String, String, String) }

/// The history file read back (core::history writes it): "[HH:MM:SS] 日本語", the English below
/// it indented to the same column, and "■ HH:MM 見出し ― 要約" for a 目次 entry.
pub fn parse_history(text: &str) -> Vec<Saved> {
    let mut out: Vec<Saved> = Vec::new();
    for raw in text.trim_start_matches('\u{feff}').lines() {
        let line = raw.trim_end_matches('\r');
        if let Some(rest) = line.strip_prefix('[') {
            let Some((time, ja)) = rest.split_once("] ") else { continue };
            if time.len() != 8 || !time.bytes().all(|b| b.is_ascii_digit() || b == b':') { continue; }
            let (ja, revised) = match ja.strip_prefix("（訂正）") { Some(j) => (j, true), None => (ja, false) };
            out.push(Saved::Line(time.into(), ja.into(), String::new(), revised));
        } else if let Some(rest) = line.strip_prefix("■ ") {
            let (hm, body) = rest.split_once(' ').unwrap_or((rest, ""));
            let (title, summary) = body.split_once(" ― ").unwrap_or((body, ""));
            out.push(Saved::Topic(hm.into(), title.into(), summary.into()));
        } else if line.starts_with("           ") {
            // the English of the line above
            if let Some(Saved::Line(_, _, en, _)) = out.last_mut() {
                if en.is_empty() { *en = line.trim().into(); }
            }
        }
    }
    out
}

/// How much two English lines share, for finding the line a rewrite belongs to.
fn overlap(a: &str, b: &str) -> usize {
    let words: std::collections::HashSet<String> = a.split_whitespace().map(|w| w.to_lowercase()).collect();
    b.split_whitespace().filter(|w| words.contains(&w.to_lowercase())).count()
}

#[derive(Default)]
pub struct Model {
    pub items: Vec<Item>,
    pub topics: Vec<Topic>,
    /// Counts every change to the 目次, so that a view knows a row it already has was rewritten.
    pub topics_rev: u64,
    pub last_lag_ms: i32,
    pub ever_had_subtitle: bool,
    pub models: String,
    interim: Option<u64>,
    conn: u32,
    max_id: i32, // highest segment id seen on this connection
    min_id: i32, // ids below this belong to a stream the user has switched away from
    next_uid: u64,
}

impl Model {
    pub fn new() -> Model { Model { last_lag_ms: -1, max_id: -1, ..Default::default() } }

    fn drop_interim(&mut self) {
        if let Some(uid) = self.interim.take() { self.items.retain(|i| i.uid != uid); }
    }

    fn add(&mut self, id: i32, ja: &str, en: &str, dim: bool) -> u64 {
        self.next_uid += 1;
        // The stamp is the one the 目次 points at, so it is kept on every confirmed line; only
        // showing it is left out while the minute has not changed.
        let (time, show_time) = if dim {
            (String::new(), false)
        } else {
            let hm = crate::core::now().hm;
            let show = self.items.last().map(|i| i.time != hm).unwrap_or(true);
            (hm, show)
        };
        self.items.push(Item { uid: self.next_uid, conn: self.conn, id, ja: ja.into(), en: en.into(), dim, time, show_time });
        if self.items.len() > MAX_ITEMS { self.items.remove(0); }
        self.next_uid
    }

    /// Lines and 目次 from a history file go in above what is on show, as lines of a connection
    /// of their own (RESTORED), so nothing the engine sends can touch them.
    /// Returns how many lines came back.
    pub fn restore(&mut self, saved: &[Saved], until: &str) -> usize {
        let mut items: Vec<Item> = Vec::new();
        let mut topics: Vec<Topic> = Vec::new();
        for s in saved {
            match s {
                Saved::Line(time, ja, en, revised) => {
                    let hm: String = time.chars().take(5).collect();
                    // a rewrite replaces the recent line it is closest to
                    if *revised && !items.is_empty() {
                        let from = items.len().saturating_sub(3);
                        let best = (from..items.len()).max_by_key(|&i| (overlap(&items[i].en, en), i)).unwrap();
                        (items[best].ja, items[best].en) = (ja.clone(), en.clone());
                        continue;
                    }
                    self.next_uid += 1;
                    let id = items.len() as i32;
                    items.push(Item { uid: self.next_uid, conn: RESTORED, id, ja: ja.clone(), en: en.clone(), dim: false, time: hm, show_time: false });
                }
                Saved::Topic(hm, title, summary) => {
                    // it starts at the first line of its minute; one saved by an older build
                    // carries the minute it was made in, which is a little later
                    let seg = items.iter().position(|i| i.time.as_str() >= hm.as_str()).unwrap_or(items.len().saturating_sub(1)) as i32;
                    let k = -(topics.len() as i32) - 1;
                    topics.push(Topic { conn: RESTORED, k, seg, title: title.clone(), summary: summary.clone(), time: hm.clone() });
                }
            }
        }
        let n = items.len();
        if n == 0 { return 0; }
        self.next_uid += 1;
        items.push(Item { uid: self.next_uid, conn: RESTORED, id: n as i32, ja: format!("――― ここまで前回の字幕（{until}）―――"), en: String::new(),
                          dim: true, time: String::new(), show_time: false });
        let mut prev = String::new();
        for i in items.iter_mut() {
            if i.time.is_empty() { continue; }
            i.show_time = i.time != prev;
            prev = i.time.clone();
        }
        items.extend(self.items.drain(..));
        let cut = items.len().saturating_sub(MAX_ITEMS);
        self.items = items.split_off(cut);
        topics.extend(self.topics.drain(..));
        let cut = topics.len().saturating_sub(MAX_ITEMS);
        self.topics = topics.split_off(cut);
        self.topics_rev += 1;
        self.ever_had_subtitle = true;
        n
    }

    /// The user switched to another stream: empty the screen, and ignore whatever the engine
    /// still sends about segments that had already started.
    pub fn clear(&mut self) {
        self.items.clear();
        self.topics.clear();
        self.interim = None;
        self.last_lag_ms = -1;
        self.min_id = self.max_id + 1;
    }

    /// Segment ids restart at 0 on every connection; what is on show stays.
    pub fn on_ready(&mut self, asr: &str, mt: &str, device: &str) {
        self.conn += 1;
        self.max_id = -1;
        self.min_id = 0;
        self.models = format!("{asr} / {mt} ({device})");
        self.drop_interim();
    }

    pub fn on_interim(&mut self, id: i32, ja: &str, en: &str) {
        if id < self.min_id { return; }
        if ja.is_empty() && en.is_empty() {
            // the engine dropped the half-heard line (music, noise, a repeat): take it off the screen
            let conn = self.conn;
            if self.interim.is_some_and(|uid| self.items.iter().any(|i| i.uid == uid && i.conn == conn && i.id == id)) {
                self.drop_interim();
            }
            return;
        }
        self.max_id = self.max_id.max(id);
        let conn = self.conn;
        // the line being spoken is the newest one: look from the end
        let current = self.interim.and_then(|uid| self.items.iter_mut().rev().find(|i| i.uid == uid && i.conn == conn && i.id == id));
        match current {
            Some(item) => {
                if !ja.is_empty() { item.ja = ja.into(); } // an empty translation keeps the one on show
                item.en = en.into();
            }
            None => {
                self.drop_interim();
                self.interim = Some(self.add(id, ja, en, true));
            }
        }
        if !ja.is_empty() { self.ever_had_subtitle = true; }
    }

    /// False when the line belongs to a stream that was switched away from.
    pub fn on_final(&mut self, id: i32, ja: &str, en: &str, lag_ms: i32) -> bool {
        if id < self.min_id { return false; }
        self.max_id = self.max_id.max(id);
        if lag_ms >= 0 { self.last_lag_ms = lag_ms; }
        // A rewrite of an earlier line arrives while the next one is being spoken: that one stays.
        let interim_id = self.interim.and_then(|u| self.items.iter().find(|i| i.uid == u).map(|i| i.id));
        if interim_id.map_or(true, |iid| iid <= id) { self.drop_interim(); }
        let conn = self.conn;
        match self.items.iter_mut().find(|i| i.conn == conn && i.id == id) {
            Some(item) => { item.ja = ja.into(); item.en = en.into(); item.dim = false; }
            None => { self.add(id, ja, en, false); }
        }
        self.ever_had_subtitle = true;
        true
    }

    /// A 目次 entry. The engine sends the same `k` again when it rewrites one.
    pub fn on_topic(&mut self, k: i32, seg: i32, title: &str, summary: &str) -> bool {
        if seg < self.min_id { return false; }
        let conn = self.conn;
        self.topics_rev += 1;
        if let Some(t) = self.topics.iter_mut().find(|t| t.conn == conn && t.k == k) {
            (t.title, t.summary) = (title.into(), summary.into());
            return true;
        }
        let time = self.find(conn, seg).map(|i| self.items[i].time.clone()).unwrap_or_else(|| crate::core::now().hm);
        self.topics.push(Topic { conn, k, seg, title: title.into(), summary: summary.into(), time });
        if self.topics.len() > MAX_ITEMS { self.topics.remove(0); }
        true
    }

    /// The first transcript line of a topic, for the click-to-scroll behaviour.
    pub fn topic_target(&self, t: &Topic) -> Option<usize> {
        self.find(t.conn, t.seg).or_else(|| self.items.iter().position(|i| i.conn == t.conn && i.id >= t.seg))
    }

    /// The confirmed line (conn, id), newest first; never the line still being spoken.
    fn find(&self, conn: u32, id: i32) -> Option<usize> {
        self.items.iter().rposition(|i| i.conn == conn && i.id == id && Some(i.uid) != self.interim)
    }
}
