//! Narrow panic-contained C ABI around the safe Rust lint API.

use std::{
    ffi::{CString, c_char},
    panic::{AssertUnwindSafe, catch_unwind},
    slice,
    str,
};

use serde_json::{Value, json};

const MAX_REQUEST_BYTES: usize = 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 9 * 1024 * 1024;

fn encode_response(response: String) -> *mut c_char {
    let response = if response.len() > MAX_RESPONSE_BYTES {
        r#"{"ok":false,"error":"Rust lint response exceeds the 9 MiB output limit"}"#.to_owned()
    } else {
        response
    };
    match CString::new(response) {
        Ok(value) => value.into_raw(),
        Err(_) => std::ptr::null_mut(),
    }
}

fn error_response(message: &str) -> *mut c_char {
    encode_response(json!({"ok": false, "error": message}).to_string())
}

/// Run the canonical Rust linter using a UTF-8 JSON request.
///
/// A successful call returns a newly allocated JSON C string containing
/// status, exit code, and report fields. Input, parsing and lint failures
/// return a structured error response. The response is owned by this
/// library and must be released with kicad_clippy_free_string.
///
/// # Safety
///
/// request_json must point to request_len readable bytes for the duration of
/// the call. The pointer must be non-null when request_len is nonzero. The
/// function never retains the request pointer after it returns.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn kicad_clippy_lint_json(
    request_json: *const u8,
    request_len: usize,
) -> *mut c_char {
    if request_json.is_null() || request_len == 0 {
        return error_response("request buffer must be non-null and non-empty");
    }
    if request_len > MAX_REQUEST_BYTES {
        return error_response("request JSON exceeds the 1 MiB input limit");
    }

    let outcome = catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: the exported function contract requires request_len readable bytes.
        let bytes = unsafe { slice::from_raw_parts(request_json, request_len) };
        let request = str::from_utf8(bytes)
            .map_err(|error| format!("request JSON is not valid UTF-8: {error}"))?;
        let report_json = kicad_clippy::api::lint_json(request)?;
        let report: Value = serde_json::from_str(&report_json)
            .map_err(|error| format!("Rust lint API returned invalid JSON: {error}"))?;
        let errors = report
            .pointer("/summary/errors")
            .and_then(Value::as_u64)
            .ok_or_else(|| "Rust lint API report omitted summary.errors".to_owned())?;
        let exit_code = if errors == 0 { 0 } else { 1 };
        Ok::<String, String>(
            json!({"ok": true, "exit_code": exit_code, "report": report}).to_string(),
        )
    }));

    match outcome {
        Ok(Ok(response)) => encode_response(response),
        Ok(Err(message)) => error_response(&message),
        Err(_) => error_response("Rust lint panic was contained at the C ABI boundary"),
    }
}

/// Release a response string allocated by kicad_clippy_lint_json.
///
/// # Safety
///
/// response_json must be null or a pointer returned by
/// kicad_clippy_lint_json that has not already been released. It must not be
/// modified or freed by the caller before this function is invoked.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn kicad_clippy_free_string(response_json: *mut c_char) {
    if !response_json.is_null() {
        // SAFETY: the function contract restricts this pointer to one live allocation from CString::into_raw.
        drop(unsafe { CString::from_raw(response_json) });
    }
}

#[cfg(test)]
mod tests {
    use super::{
        MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, encode_response, kicad_clippy_free_string,
        kicad_clippy_lint_json,
    };
    use serde_json::Value;
    use std::{ffi::CStr, ptr};

    /// Null requests produce an owned structured error rather than dereferencing a null pointer.
    #[test]
    fn rejects_null_request_pointer() {
        let response = unsafe { kicad_clippy_lint_json(ptr::null(), 0) };
        assert!(!response.is_null());
        let text = unsafe { CStr::from_ptr(response) }.to_string_lossy();
        assert!(text.contains("ok"));
        unsafe { kicad_clippy_free_string(response) };
    }

    /// Reports are capped before their response pointer crosses the native boundary.
    #[test]
    fn caps_large_responses_with_a_small_owned_error() {
        let response = encode_response("x".repeat(MAX_RESPONSE_BYTES + 1));
        assert!(!response.is_null());
        let text = unsafe { CStr::from_ptr(response) }.to_string_lossy();
        assert!(text.contains("9 MiB"));
        unsafe { kicad_clippy_free_string(response) };
    }

    /// Calls the public Rust library through the actual C ABI and returns its versioned report.
    #[test]
    fn valid_request_round_trips_through_the_c_abi() {
        use std::path::Path;

        let fixture = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../tests/fixtures/minimal.kicad_sch");
        assert!(fixture.is_file(), "fixture is missing: {}", fixture.display());
        let request = serde_json::json!({
            "schematic": fixture.to_string_lossy(),
            "skip_erc": true
        })
        .to_string();
        let response = unsafe { kicad_clippy_lint_json(request.as_ptr(), request.len()) };
        if response.is_null() {
            assert!(false, "Rust FFI did not allocate a response");
            return;
        }
        let text = unsafe { CStr::from_ptr(response) }.to_string_lossy().into_owned();
        unsafe { kicad_clippy_free_string(response) };
        let parsed = serde_json::from_str::<Value>(&text);
        assert!(parsed.is_ok(), "invalid FFI response: {text}");
        if let Ok(value) = parsed {
            assert_eq!(value["ok"], true);
            assert_eq!(value["exit_code"], 0);
            assert_eq!(value["report"]["schema_version"], "1");
            assert!(value["report"]["diagnostics"].is_array());
        }
    }

    /// The length cap is checked before the request pointer is read.
    #[test]
    fn rejects_oversized_request_before_reading_input() {
        let byte = 0_u8;
        let response = unsafe { kicad_clippy_lint_json(&byte, MAX_REQUEST_BYTES + 1) };
        assert!(!response.is_null());
        let text = unsafe { CStr::from_ptr(response) }.to_string_lossy();
        assert!(text.contains("1 MiB"));
        unsafe { kicad_clippy_free_string(response) };
    }
}
