from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def test_weekly_release_is_manual_and_checks_the_bot_token_before_checkout():
    workflow = load("weekly-release.yml")
    assert set(workflow[True]) == {"workflow_dispatch"}
    assert workflow[True]["workflow_dispatch"]["inputs"]["version"]["required"] is True
    guard, checkout, *steps = workflow["jobs"]["prepare"]["steps"]
    assert guard["if"] == "${{ !inputs.dry_run }}"
    assert guard["env"]["RELEASE_PUSH_TOKEN"] == "${{ secrets.RELEASE_PUSH_TOKEN }}"
    assert "exit 1" in guard["run"]
    assert checkout["uses"] == "actions/checkout@v4"
    assert checkout["with"]["token"] == "${{ secrets.RELEASE_PUSH_TOKEN || (inputs.dry_run && github.token) }}"
    prepare = next(step for step in steps if step.get("name") == "Prepare the weekly release PR")
    assert prepare["env"]["RELEASE_PUSH_TOKEN"] == "${{ secrets.RELEASE_PUSH_TOKEN }}"
    assert prepare["env"]["GH_TOKEN"] == "${{ inputs.dry_run && github.token || '' }}"


def test_package_ci_runs_only_for_upstream_weekly_release_prs():
    workflow = load("installer-package.yml")
    package = workflow["jobs"]["package"]
    expected = (
        "github.event_name == 'pull_request' && "
        "github.event.pull_request.head.repo.full_name == github.repository && "
        "github.head_ref == 'release/weekly' && "
        "github.event.pull_request.base.ref == github.event.repository.default_branch"
    )
    assert package["if"] == expected
    checkout = next(step for step in package["steps"] if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    assert checkout["with"]["repository"] == "${{ github.event.pull_request.head.repo.full_name }}"
    command = next(step for step in package["steps"] if step.get("name") == "Package the exact PR head")
    assert "--candidate-sha ${{ github.event.pull_request.head.sha }}" in command["run"]
    assert "--workflow-run ${{ github.run_id }}" in command["run"]
    assert "--workflow-attempt ${{ github.run_attempt }}" in command["run"]
    upload = next(step for step in package["steps"] if step.get("uses") == "actions/upload-artifact@v7")
    assert upload["with"]["name"] == "saw-installer-candidate-${{ github.run_attempt }}"


def test_pattern_e2e_has_a_release_candidate_case_pinned_to_the_package_artifact():
    workflow = load("pattern-e2e.yml")
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["package_attempt"]["type"] == "number"
    assert inputs["package_artifact"]["type"] == "string"
    assert inputs["candidate_sha"]["type"] == "string"
    assert inputs["release_candidate"]["type"] == "boolean"
    assert inputs["package_run"]["type"] == "number"
    execute = workflow["jobs"]["execute"]
    assert execute["permissions"]["actions"] == "read"
    assert execute["outputs"]["result_artifact"] == (
        "pattern-e2e-results-${{ github.run_attempt }}")
    upload = next(step for step in execute["steps"]
                  if step.get("uses") == "actions/upload-artifact@v7")
    assert upload["with"]["name"] == "pattern-e2e-results-${{ github.run_attempt }}"
    report = workflow["jobs"]["report"]
    report_download = next(step for step in report["steps"]
                           if step.get("uses") == "actions/download-artifact@v8")
    assert report_download["with"]["name"] == "${{ needs.execute.outputs.result_artifact }}"
    download = next(step for step in execute["steps"]
                    if step.get("uses") == "actions/download-artifact@v8")
    assert download["if"] == "${{ inputs.release_candidate }}"
    assert download["with"]["run-id"] == "${{ inputs.package_run }}"
    assert download["with"]["artifact-ids"] == "${{ needs.prepare.outputs.package_id }}"
    prepare_env = next(step for step in workflow["jobs"]["prepare"]["steps"]
                       if step.get("id") == "control")["env"]
    assert prepare_env["CI_RELEASE_CANDIDATE"] == "${{ inputs.release_candidate }}"
    assert prepare_env["CI_CANDIDATE_SHA"] == "${{ inputs.candidate_sha }}"
    execute_env = next(step for step in execute["steps"]
                       if step.get("name") == "Install the release candidate archive")["env"]
    assert execute_env["CI_PACKAGE_ATTEMPT"] == "${{ inputs.package_attempt }}"
    assert execute_env["CI_PACKAGE_ARTIFACT"] == "${{ inputs.package_artifact }}"


def test_publication_qualifies_after_merge_and_publishes_only_explicit_ids():
    workflow = load("installer-publication.yml")
    qualify = workflow["jobs"]["qualify"]
    assert qualify["if"].replace("\n", " ").strip() == (
        "github.event_name == 'pull_request' && "
        "github.event.action == 'closed' && "
        "github.event.pull_request.merged == true && "
        "github.event.pull_request.head.repo.full_name == github.repository && "
        "github.event.pull_request.head.ref == 'release/weekly' && "
        "github.event.pull_request.base.ref == github.event.repository.default_branch"
    )
    assert qualify["permissions"]["actions"] == "write"
    checkout = next(step for step in qualify["steps"] if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.merge_commit_sha }}"
    dispatch = next(step for step in qualify["steps"]
                    if step.get("name") == "Qualify the accepted release")
    assert dispatch["run"] == "python scripts/ci/release_handoff.py qualify"

    publish = workflow["jobs"]["publish"]
    assert "github.event_name == 'workflow_dispatch'" in publish["if"]
    assert "github.event.repository.default_branch" in publish["if"]
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    for key in ("pr_number", "candidate_sha", "merge_sha", "package_run", "package_attempt",
                "package_artifact", "e2e_results"):
        assert inputs[key]["required"] is True
    downloads = [step for step in publish["steps"]
                 if step.get("uses") == "actions/download-artifact@v8"]
    assert downloads[0]["with"]["run-id"] == "${{ inputs.package_run }}"
    assert downloads[0]["with"]["artifact-ids"] == "${{ steps.select.outputs.package_id }}"
    for index, mode in enumerate(("vm", "container", "kata"), start=1):
        assert downloads[index]["with"]["run-id"] == \
            f"${{{{ fromJSON(inputs.e2e_results).{mode}.e2e_run }}}}"
        assert downloads[index]["with"]["artifact-ids"] == \
            f"${{{{ steps.select.outputs.{mode}_e2e_id }}}}"
        assert downloads[index]["with"]["path"] == f"pattern-e2e-results/{mode}"
    command = next(step for step in publish["steps"]
                   if step.get("name") == "Publish the exact tested archive")["run"]
    for flag, variable in (("package-run", "PACKAGE_RUN"), ("package-attempt", "PACKAGE_ATTEMPT"),
                           ("package-artifact", "PACKAGE_ARTIFACT"), ("e2e-selection", "E2E_RESULTS")):
        assert f'--{flag} "${variable}"' in command


def test_requalification_checks_out_the_accepted_commit_and_dispatches_e2e():
    workflow = load("installer-requalification.yml")
    assert set(workflow[True]) == {"workflow_dispatch"}
    steps = workflow["jobs"]["repackage"]["steps"]
    accepted = next(step for step in steps if step.get("with", {}).get("path") == "accepted")
    assert accepted["with"]["ref"] == "${{ steps.merge.outputs.sha }}"
    assert any(step.get("run") == "python scripts/ci/release_handoff.py recovery-dispatch"
               for step in steps)
