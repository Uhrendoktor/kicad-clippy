//! Programmatic JSON API shared by the CLI and native KUA extension.

use std::path::PathBuf;

use serde::{Deserialize, Serialize};

/// Inputs for one lint operation.
///
/// The request mirrors the CLI's supported lint options so the native
/// extension and CLI execute one canonical Rust rule pipeline.
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct LintRequest {
    /// Root `.kicad_sch` file to analyze.
    pub schematic: PathBuf,
    /// Skip native `KiCad` ERC; Rust schematic rules still run.
    #[serde(default)]
    pub skip_erc: bool,
    /// Optional explicit path or command name for kicad-cli.
    #[serde(default)]
    pub kicad_cli: Option<PathBuf>,
    /// Optional `KiCad` project file for project netclass settings.
    #[serde(default)]
    pub project: Option<PathBuf>,
    /// Optional JSON component-intent profile.
    #[serde(default)]
    pub profile: Option<PathBuf>,
    /// Optional TOML built-in rule policy.
    #[serde(default)]
    pub policy: Option<PathBuf>,
    /// Optional `KiCad` PCB file for profile-backed board checks.
    #[serde(default)]
    pub board: Option<PathBuf>,
    /// Require complete component-intent metadata; requires a profile.
    #[serde(default)]
    pub strict: bool,
}

/// Run the canonical Rust linter and return its versioned JSON report.
///
/// # Arguments
///
/// * `request_json` — UTF-8 JSON object matching `LintRequest`. Unknown keys are rejected.
///
/// # Returns
///
/// Pretty-printed report JSON using the same schema and rule engine as the CLI.
///
/// # Errors
///
/// Returns a descriptive error for malformed requests, schematic parsing,
/// native ERC/netlist execution, project/profile validation, or serialization.
pub fn lint_json(request_json: &str) -> Result<String, String> {
    let request: LintRequest = serde_json::from_str(request_json)
        .map_err(|error| format!("invalid lint request JSON: {error}"))?;
    let (report, _source) =
        crate::cli::build_lint_output(&request).map_err(|error| error.to_string())?;
    serde_json::to_string_pretty(&report)
        .map_err(|error| format!("could not serialize lint report: {error}"))
}

#[cfg(test)]
mod tests {
    use super::lint_json;
    use std::path::Path;

    /// The public API validates option names before attempting file I/O.
    #[test]
    fn rejects_unknown_request_fields() {
        let result = lint_json(r#"{"schematic":"missing.kicad_sch","unknown_option":true}"#);
        assert!(result.is_err());
        assert!(
            result
                .err()
                .is_some_and(|error| error.contains("unknown field"))
        );
    }

    /// The API returns the same versioned report contract without writing CLI output.
    #[test]
    fn lints_a_schematic_with_erc_skipped() {
        let fixture = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests")
            .join("fixtures")
            .join("minimal.kicad_sch");
        let request = serde_json::json!({
            "schematic": fixture.to_string_lossy(),
            "skip_erc": true
        })
        .to_string();
        let result = lint_json(&request);
        assert!(result.is_ok(), "{:?}", result.as_ref().err());
        if let Ok(report) = result {
            let parsed = serde_json::from_str::<serde_json::Value>(&report);
            assert!(parsed.is_ok());
            if let Ok(value) = parsed {
                assert_eq!(value["schema_version"], "1");
                assert_eq!(value["erc_skipped"], true);
                assert!(value["diagnostics"].is_array());
                assert!(value["summary"]["errors"].is_number());
            }
        }
    }
}
