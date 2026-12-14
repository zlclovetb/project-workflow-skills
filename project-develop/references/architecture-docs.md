# Architecture knowledge lifecycle

This is the shared contract for architecture discovery, initialization and documentation maintenance through project-workflow/project-develop. Follow project search tools and authorization. Reuse existing architecture documents and ADR locations; default to `docs/architecture/README.md` as the index/overview only when the project has none. Do not create a competing architecture tree.

## First initialization

Full workflow initialization also includes the [test workspace initialization](verification-assets.md#first-initialization); creating architecture pages alone does not complete that request. An explicitly documentation-only or read-only stage keeps its existing boundary and reports any remaining workspace setup instead of creating it implicitly.

On an explicit first workflow/project initialization, inspect existing documentation, top-level manifests, module boundaries and representative application entry/configuration files. Produce an actual source-backed overview and index before claiming initialization complete; links or empty templates alone are insufficient. Record the verified scope, source paths/symbols, verification date and source revision when available. Distinguish current working-tree observations from committed or deployed behavior. Summarize responsibilities, declared dependencies, major request/data paths, existing shared capabilities and important constraints. Mark unknowns explicitly rather than inventing details.

Create subsystem pages only where the current task needs deeper knowledge; existing documents can supply that detail by link. Do not scan every source file to fill a catalog. Initialization is complete for the stated coverage, not a claim that every subsystem is understood. Re-running initialization preserves existing content and fills only demonstrated gaps; it does not rewrite the tree or just refresh dates.

On ordinary tasks, read the index and relevant subsystem/ADR pages first, then verify the affected contracts, implementation and callers through project tools. Missing documentation is not a prerequisite for a repository-wide scan: inspect the needed scope and add only the navigation/detail it warrants. Read-only or stage-limited tasks do not silently initialize or write documents; report the gap and continue authorized investigation.

## Top-down design

Within the task's blast radius, establish business goals and existing system boundaries before drilling into domain ownership, module/dependency direction, data/state flow, interfaces and implementation. Ground each material decision in current source, not document freshness alone. Prefer existing services/components and stable contracts, then composition or a local change. Introduce an abstraction only for a demonstrated shared semantic responsibility, not merely similar syntax or hypothetical growth. Select the simplest complete solution and explain material tradeoffs, affected callers, compatibility/state risks and necessary validation. A small task needs a small investigation; do not force multiple designs or whole-system inspection.

Before changing significant architecture, a shared data model, public interface or complex state, settle the affected contract before dependent implementation. In the existing spec, ticket, architecture note or conversation, capture the observed problem, what can be reused, the chosen minimal solution and material tradeoffs. Identify owners, callers, example inputs/outputs, state transitions and how to verify the design. For migrations or shared state include compatibility, failure recovery and rollback where applicable.

Check the design against callers and failure cases before handing it off. For high-impact, hard-to-reverse decisions obtain an independent design check before dependent writes. The designer can explain choices but cannot approve their own design. Resolve routine technical choices from evidence. Ask the user only for material unresolved business decisions, risk acceptance or missing authorization. Revisit the affected contract if integration contradicts it.

## Maintenance during development

Use the actual task diff and confirmed decisions to identify documentation impact. At task start note the baseline and preserve unrelated pre-existing edits; include staged, unstaged, newly added, moved and deleted files in the task's scope. When a repository is not under Git, compare the known before/after artifacts. Do not infer an architectural change from a filename or timestamp alone.

Update relevant pages when the change alters module ownership/dependencies, public contracts, application entry/data paths, persistence/schema, transaction/async order, distributed state, shared abstractions, compatibility or important architectural decisions. Implementation owners update source-backed factual sections alongside their change. Keep the overview/index consistent when a module/page is added, renamed or removed. Reuse existing ADR conventions only for significant accepted tradeoffs; do not invent an ADR for every fix. Source paths/symbols and each page/section's verified scope make changed paths useful navigation without a separate registry.

For a local bug fix, formatting, tests or copy change that leaves documented contracts intact, do not rewrite architecture pages or refresh their dates. Record a short “architecture docs unchanged; <reason>” in the existing delivery/acceptance note when that judgment matters. No separate per-task ledger, role regression, model call or full scan is required merely for this decision.

Before delivery compare affected architecture statements with the final implementation and accepted decisions: update stale facts, remove or repair moved/deleted references and label unresolved coverage. Never rewrite history/ADRs to pretend a decision was accepted. If documentation and source disagree, investigate the owning source and reconcile the affected scope; a document's recent date is not proof. Missing required updates keep documentation acceptance pending. In read-only work report the mismatch instead of editing it.

The main owner coordinates this maintenance as part of the existing workflow; architect supplies bounded read-only design advice/review and worker/owner writes the pages. Use existing independent review's documentation/architecture lenses, not a separate routine architecture reviewer. A design author cannot independently approve that design. A follow-up requires a relevant new diff/evidence/issue under the role contract.

This is change-driven agent behavior, not an installed Git/IDE watcher, scheduled rescan or automatic approval. Outside the workflow, edits are reconciled when a later task touches the relevant area. If sources cannot be verified, retain explicit uncertainty and the affected acceptance gap. Documentation never replaces necessary compilation, business acceptance, single-node/cluster checks or authorization.
