//! Moving the history files when the user picks another folder for them. Plain file work, with
//! nothing of Windows in it, so that it can be tried on its own.
use std::{fs, io, path::{Path, PathBuf}};

/// What a move did: the files that went over (old path, new path) and the ones that did not.
#[derive(Default, Debug)]
pub struct Moved { pub done: Vec<(PathBuf, PathBuf)>, pub failed: Vec<(PathBuf, String)> }

/// The same folder, however it was written (case, a trailing separator, `.` in the path).
pub fn same_dir(a: &Path, b: &Path) -> bool {
    let norm = |p: &Path| fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf()).to_string_lossy().to_lowercase()
        .trim_end_matches(['\\', '/']).to_string();
    norm(a) == norm(b)
}

/// True for the files the app writes: `<stamp>.txt` and nothing else in the folder.
pub fn is_history(p: &Path) -> bool {
    p.is_file() && p.extension().map(|x| x.eq_ignore_ascii_case("txt")).unwrap_or(false)
}

/// Moves every history file in `from` into `to` (made if need be). A name already taken there
/// gets a number (`name-2.txt`), so nothing is ever written over. A move across drives is a copy
/// and then a delete; if the delete fails, the copy goes again, so no file ends up in both places.
/// `from` itself is removed once it is empty.
pub fn move_all(from: &Path, to: &Path) -> io::Result<Moved> {
    fs::create_dir_all(to)?;
    let mut out = Moved::default();
    if same_dir(from, to) { return Ok(out); }
    let Ok(entries) = fs::read_dir(from) else { return Ok(out) }; // nothing saved yet
    let mut files: Vec<PathBuf> = entries.flatten().map(|e| e.path()).filter(|p| is_history(p)).collect();
    files.sort();
    for src in files {
        let dst = free_name(to, &src);
        match move_one(&src, &dst) {
            Ok(()) => out.done.push((src, dst)),
            Err(e) => out.failed.push((src, e.to_string())),
        }
    }
    let _ = fs::remove_dir(from); // only when empty: anything else of the user's stays where it was
    Ok(out)
}

fn free_name(dir: &Path, src: &Path) -> PathBuf {
    let name = src.file_name().unwrap_or_default();
    let first = dir.join(name);
    if !first.exists() { return first; }
    let stem = src.file_stem().unwrap_or_default().to_string_lossy().to_string();
    let ext = src.extension().map(|x| format!(".{}", x.to_string_lossy())).unwrap_or_default();
    (2..).map(|n| dir.join(format!("{stem}-{n}{ext}"))).find(|p| !p.exists()).unwrap()
}

fn move_one(src: &Path, dst: &Path) -> io::Result<()> {
    if fs::rename(src, dst).is_ok() { return Ok(()); }
    // another drive: copy, and take the original away only once the copy is whole
    if let Err(e) = fs::copy(src, dst) { let _ = fs::remove_file(dst); return Err(e); }
    if let Err(e) = fs::remove_file(src) { let _ = fs::remove_file(dst); return Err(e); }
    Ok(())
}
