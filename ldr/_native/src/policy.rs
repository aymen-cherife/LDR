use aho_corasick::{AhoCorasick, AhoCorasickKind};

pub struct Policy {
    pub prefixes: Vec<Vec<u8>>,
    pub secrets: Vec<Vec<u8>>,
    pub arguments: Vec<(Vec<u8>, bool)>,
    markers: AhoCorasick,
    fold_temp_hints: bool,
    names: regex::Regex,
}
impl Policy {
    pub fn new(
        prefixes: Vec<String>,
        secrets: Vec<Vec<u8>>,
        arguments: Vec<(Vec<u8>, bool)>,
        markers: Vec<String>,
        fold_temp_hints: bool,
    ) -> Result<Self, String> {
        let markers = AhoCorasick::builder()
            .kind(Some(AhoCorasickKind::DFA))
            .ascii_case_insensitive(true)
            .build(markers)
            .map_err(|err| err.to_string())?;
        Ok(Self{prefixes:prefixes.into_iter().map(String::into_bytes).collect(),secrets,arguments,markers,fold_temp_hints,
            names:regex::Regex::new(r"(?i)(?:^|_)(?:password|passwd|secret|cl[iİı]ent_?secret|ap[iİı]_?key|ap[iİı]_?token|auth_?token|access_?token|refresh_?token|author[iİı]zat[iİı]on|cook[iİı]e|sess[iİı]on_?[iİı]d|pr[iİı]vate_?key|connect[iİı]on_?str[iİı]ng|credent[iİı]als?)(?:$|_)").unwrap()})
    }
    // None is a policy case delegated to the exact Python detector, never guessed.
    pub fn secret(&self, data: &[u8]) -> Option<bool> {
        if !data.is_ascii() { return None; }
        for s in &self.secrets {
            if !s.is_empty() && data.windows(s.len()).any(|v| v == s) {
                return Some(true);
            }
        }
        for (s, long) in &self.arguments {
            if !s.is_empty() && (data == s || *long && data.windows(s.len()).any(|v| v == s)) {
                return Some(true);
            }
        }
        if self
                .prefixes
                .iter()
                .any(|p| !p.is_empty() && (
                    // Only route a possible hint. Python still makes the
                    // normalization/redaction decision. Non-ASCII prefixes
                    // may case-fold to ASCII, so delegate conservatively.
                    self.fold_temp_hints && !p.is_ascii()
                    || data.windows(p.len()).any(|s| s == p
                        || self.fold_temp_hints && s.eq_ignore_ascii_case(p))))
            || self.markers.is_match(data)
        {
            // The blueprint assigns these decisions to Python's own policy.
            return None;
        }
        Some(false)
    }

    pub fn secret_name(&self, data: &[u8]) -> bool {
        let text = String::from_utf8_lossy(data);
        if !text.as_bytes().windows(2).any(|w| {
            (w[0].is_ascii_lowercase() || w[0].is_ascii_digit()) && w[1].is_ascii_uppercase()
        }) {
            return self.names.is_match(&text);
        }
        let mut camel = String::new();
        let mut previous = None;
        for c in text.chars() {
            if c.is_ascii_uppercase()
                && previous.is_some_and(|p: char| p.is_ascii_lowercase() || p.is_ascii_digit())
            {
                camel.push('_')
            }
            camel.push(c);
            previous = Some(c);
        }
        self.names.is_match(&camel)
    }
}
