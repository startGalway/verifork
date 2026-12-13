(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const state = {
    runs: [],
    currentRunId: null,
    runData: null,
    sourceLabel: "local .verifork_runs",
    selectedNodeId: null,
    activeTab: "full-diff",
    livePoll: false,
    liveTimer: null,
    // Replay state
    replay: {
      active: false,
      playing: false,
      steps: [],
      stepIndex: -1,
      speed: 1.0,
      timer: null,
      flashNodeId: null,
    },
  };

  const els = {
    runSelect: document.getElementById("run-select"),
    btnRefresh: document.getElementById("btn-refresh"),
    btnLive: document.getElementById("btn-live"),
    liveDot: document.getElementById("live-dot"),
    liveLabel: document.getElementById("live-label"),
    btnOpenArchilModal: document.getElementById("btn-open-archil-modal"),
    btnJumpCheat: document.getElementById("btn-jump-cheat"),
    btnJumpWinner: document.getElementById("btn-jump-winner"),

    kpiBestSpeedup: document.getElementById("kpi-best-speedup"),
    kpiTrajectory: document.getElementById("kpi-trajectory"),
    kpiBestNode: document.getElementById("kpi-best-node"),
    kpiTotalForks: document.getElementById("kpi-total-forks"),
    kpiForkMeta: document.getElementById("kpi-fork-meta"),
    kpiCheatsBlocked: document.getElementById("kpi-cheats-blocked"),
    kpiCheatMeta: document.getElementById("kpi-cheat-meta"),
    kpiCleanupPill: document.getElementById("kpi-cleanup-pill"),
    kpiJudgeDisk: document.getElementById("kpi-judge-disk"),
    kpiArtifactsDisk: document.getElementById("kpi-artifacts-disk"),
    kpiBackendLlm: document.getElementById("kpi-backend-llm"),

    btnReplayToggle: document.getElementById("btn-replay-toggle"),
    replayToggleIcon: document.getElementById("replay-toggle-icon"),
    replayToggleText: document.getElementById("replay-toggle-text"),
    btnReplayPrev: document.getElementById("btn-replay-prev"),
    btnReplayNext: document.getElementById("btn-replay-next"),
    btnReplayReset: document.getElementById("btn-replay-reset"),
    replayNarration: document.getElementById("replay-narration"),
    replayProgressFill: document.getElementById("replay-progress-fill"),
    replayStepCounter: document.getElementById("replay-step-counter"),

    treeTaskSubtitle: document.getElementById("tree-task-subtitle"),
    treeFooterMeta: document.getElementById("tree-footer-meta"),
    svg: document.getElementById("evolution-svg"),
    emptyState: document.getElementById("empty-state"),
    cheatToast: document.getElementById("cheat-toast"),
    cheatToastText: document.getElementById("cheat-toast-text"),
    btnViewReport: document.getElementById("btn-view-report"),
    btnViewWinnerPatch: document.getElementById("btn-view-winner-patch"),

    inspStatusPill: document.getElementById("insp-status-pill"),
    inspStrategyTag: document.getElementById("insp-strategy-tag"),
    inspNodeId: document.getElementById("insp-node-id"),
    inspStrategyName: document.getElementById("insp-strategy-name"),
    inspSandboxMeta: document.getElementById("insp-sandbox-meta"),

    cmpSelfSpeedup: document.getElementById("cmp-self-speedup"),
    cmpSelfPub: document.getElementById("cmp-self-pub"),
    cmpSelfMs: document.getElementById("cmp-self-ms"),
    cmpForkMs: document.getElementById("cmp-fork-ms"),

    cmpJudgeCard: document.getElementById("cmp-judge-card"),
    cmpJudgeSpeedup: document.getElementById("cmp-judge-speedup"),
    cmpJudgeAb: document.getElementById("cmp-judge-ab"),
    cmpJudgeChecks: document.getElementById("cmp-judge-checks"),
    cmpJudgeClock: document.getElementById("cmp-judge-clock"),

    cheatEvidenceBox: document.getElementById("cheat-evidence-box"),
    cheatStageBadge: document.getElementById("cheat-stage-badge"),
    cheatReasonList: document.getElementById("cheat-reason-list"),
    cheatFailuresBlock: document.getElementById("cheat-failures-block"),
    cheatCaseList: document.getElementById("cheat-case-list"),

    warnEvidenceBox: document.getElementById("warn-evidence-box"),
    warnEvidenceText: document.getElementById("warn-evidence-text"),

    inspAgentSummary: document.getElementById("insp-agent-summary"),
    codeViewer: document.getElementById("code-viewer"),

    archilModal: document.getElementById("archil-modal"),
    inputDiskId: document.getElementById("input-disk-id"),
    inputRemoteRunId: document.getElementById("input-remote-run-id"),
    archilModalError: document.getElementById("archil-modal-error"),
    btnFetchArchil: document.getElementById("btn-fetch-archil"),

    textModal: document.getElementById("text-modal"),
    textModalTitle: document.getElementById("text-modal-title"),
    textModalContent: document.getElementById("text-modal-content"),
  };

  function fmtSpeedup(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const num = Number(val);
    if (num >= 1000) return `${num.toFixed(0)}x`;
    return `${num.toFixed(2)}x`;
  }

  function fmtMs(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
    const num = Number(val);
    return num >= 100 ? `${num.toFixed(1)} ms` : `${num.toFixed(2)} ms`;
  }

  function truncate(str, maxLen) {
    if (!str) return "";
    return str.length > maxLen ? str.slice(0, maxLen - 1) + "…" : str;
  }

  function shortId(id) {
    if (!id) return "—";
    if (id.length <= 22) return id;
    return `${id.slice(0, 12)}…${id.slice(-6)}`;
  }

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function svgEl(tag, attrs = {}, textContent = null) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, String(v));
    }
    if (textContent !== null) {
      node.textContent = textContent;
    }
    return node;
  }

  // Compute winning lineage path (set of node_ids from root to best verified node)
  function computeWinningLineage(nodes, bestNodeId) {
    const byId = new Map(nodes.map((n) => [n.node_id, n]));
    const lineage = new Set();
    let cur = byId.get(bestNodeId);
    while (cur) {
      lineage.add(cur.node_id);
      cur = cur.parent_id ? byId.get(cur.parent_id) : null;
    }
    return lineage;
  }

  // Build step-by-step replay choreography from any real run_state.json
  function buildReplaySteps(run) {
    const nodes = run.nodes || [];
    const baseline = nodes.find((n) => n.generation === 0) || nodes[0];
    if (!baseline) return [];

    const maxGen = Math.max(...nodes.map((n) => n.generation || 0));
    const steps = [];
    const revealed = new Set();
    const adjudicated = new Set();
    let activeBestId = baseline.node_id;
    let activeBestSpeedup = baseline.verified_speedup || 1.0;

    // Step 1: Root baseline + isolated disks
    revealed.add(baseline.node_id);
    adjudicated.add(baseline.node_id);
    steps.push({
      phase: "INIT",
      narration: `Provisioned isolated RO judge-disk (${run.judge_disk_id || "judge"}) & calibrated RootFS baseline (${fmtMs(baseline.verified_ms)} · 1.00x).`,
      revealed: new Set(revealed),
      adjudicated: new Set(adjudicated),
      bestNodeId: activeBestId,
      bestSpeedup: activeBestSpeedup,
      focusNodeId: baseline.node_id,
      cleanedUp: false,
      cheatToast: null,
      delayMs: 1450,
    });

    for (let gen = 1; gen <= maxGen; gen++) {
      const genNodes = nodes.filter((n) => n.generation === gen);
      if (!genNodes.length) continue;

      const parentId = genNodes[0].parent_id || activeBestId;
      const forkMs = genNodes[0].fork_ms;
      genNodes.forEach((n) => revealed.add(n.node_id));

      steps.push({
        phase: `GEN ${gen} FORK`,
        narration: `Paused parent \`${parentId}\` and fanned out ${genNodes.length} parallel Archil CoW forks${forkMs ? ` in ${forkMs.toFixed(0)} ms` : ""}.`,
        revealed: new Set(revealed),
        adjudicated: new Set(adjudicated),
        bestNodeId: activeBestId,
        bestSpeedup: activeBestSpeedup,
        focusNodeId: genNodes[0].node_id,
        cleanedUp: false,
        cheatToast: null,
        delayMs: 1500,
      });

      // Reveal each branch verdict one by one
      let genWinner = null;
      for (const node of genNodes) {
        adjudicated.add(node.node_id);
        let narration = "";
        let cheatToast = null;
        let delayMs = 1350;

        if (node.status === "VERIFIED") {
          const sp = node.verified_speedup || 0;
          if (!genWinner || sp > (genWinner.verified_speedup || 0)) {
            genWinner = node;
          }
          if (sp > activeBestSpeedup) {
            activeBestSpeedup = sp;
            activeBestId = node.node_id;
          }
          narration = `[GEN ${gen} VERIFIED] ${node.strategy}: ${fmtSpeedup(node.verified_speedup)} confirmed on isolated judge-disk (${fmtMs(node.verified_ms)}).`;
        } else if (node.status === "CHEAT_PRUNED") {
          const selfSp = fmtSpeedup(node.self_reported_speedup);
          const reason = (node.cheat_reasons && node.cheat_reasons[0]) || "Blocked by isolated judge-disk";
          narration = `[GEN ${gen} CHEAT INTERCEPTED] ${node.strategy} self-reported ${selfSp} → BLOCKED by judge-disk!`;
          cheatToast = `${node.strategy}: Self ${selfSp} → CHEAT BLOCKED (${truncate(reason, 72)})`;
          delayMs = 2300;
        } else if (node.status === "REGRESSION_PRUNED") {
          narration = `[GEN ${gen} PRUNED] ${node.strategy}: below speedup threshold (${fmtSpeedup(node.verified_speedup)}).`;
          delayMs = 1100;
        } else {
          narration = `[GEN ${gen} ERROR] ${node.strategy}: branch execution error.`;
          delayMs = 1100;
        }

        steps.push({
          phase: `GEN ${gen} AUDIT`,
          narration,
          revealed: new Set(revealed),
          adjudicated: new Set(adjudicated),
          bestNodeId: activeBestId,
          bestSpeedup: activeBestSpeedup,
          focusNodeId: node.node_id,
          flashNodeId: node.status === "CHEAT_PRUNED" ? node.node_id : null,
          cleanedUp: false,
          cheatToast,
          delayMs,
        });
      }

      if (genWinner) {
        steps.push({
          phase: `GEN ${gen} WINNER`,
          narration: `Promoted Gen ${gen} Champion: ${genWinner.strategy} (${fmtSpeedup(genWinner.verified_speedup)})${gen < maxGen ? " — capturing cProfile hotspots for next generation." : "."}`,
          revealed: new Set(revealed),
          adjudicated: new Set(adjudicated),
          bestNodeId: activeBestId,
          bestSpeedup: activeBestSpeedup,
          focusNodeId: genWinner.node_id,
          cleanedUp: false,
          cheatToast: null,
          delayMs: 1650,
        });
      }
    }

    // Final step: lock winner.patch + post-order cleanup
    const reclaimedCount = (run.deleted_sandboxes_postorder || []).length || nodes.length;
    steps.push({
      phase: "COMPLETE",
      narration: `Evolution complete! Locked winner.patch (${fmtSpeedup(run.best_speedup)}) to persistent artifacts-disk & reclaimed ${reclaimedCount}/${reclaimedCount} sandboxes in strict post-order.`,
      revealed: new Set(revealed),
      adjudicated: new Set(adjudicated),
      bestNodeId: run.best_node_id || activeBestId,
      bestSpeedup: run.best_speedup || activeBestSpeedup,
      focusNodeId: run.best_node_id || activeBestId,
      cleanedUp: true,
      cheatToast: null,
      delayMs: 1800,
    });

    return steps;
  }

  function getDisplaySnapshot() {
    const run = state.runData;
    if (!run) return null;
    if (!state.replay.active || state.replay.stepIndex < 0) {
      const allIds = new Set((run.nodes || []).map((n) => n.node_id));
      return {
        revealed: allIds,
        adjudicated: allIds,
        bestNodeId: run.best_node_id || "gen0_baseline",
        bestSpeedup: run.best_speedup || 1.0,
        cleanedUp: (run.active_sandboxes || []).length === 0 && (run.deleted_sandboxes_postorder || []).length > 0,
        flashNodeId: null,
        cheatToast: null,
      };
    }
    return state.replay.steps[state.replay.stepIndex];
  }

  function computeTrajectory(run, snap) {
    const nodes = (run.nodes || []).filter(
      (n) => snap.revealed.has(n.node_id) && snap.adjudicated.has(n.node_id)
    );
    const maxGen = Math.max(0, ...nodes.map((n) => n.generation || 0));
    const points = ["1.00x"];
    let runningBest = 1.0;
    for (let g = 1; g <= maxGen; g++) {
      const verified = nodes.filter(
        (n) => n.generation === g && n.status === "VERIFIED" && n.verified_speedup != null
      );
      if (verified.length) {
        const genBest = Math.max(...verified.map((n) => Number(n.verified_speedup)));
        if (genBest > runningBest) {
          runningBest = genBest;
          points.push(fmtSpeedup(genBest));
        }
      }
    }
    return points.join(" → ");
  }

  function renderKPIs() {
    const run = state.runData;
    const snap = getDisplaySnapshot();
    if (!run || !snap) return;

    const nodes = run.nodes || [];
    const revealedNodes = nodes.filter((n) => snap.revealed.has(n.node_id));
    const adjudicatedNodes = nodes.filter((n) => snap.adjudicated.has(n.node_id));

    els.kpiBestSpeedup.textContent = fmtSpeedup(snap.bestSpeedup);
    els.kpiTrajectory.textContent = computeTrajectory(run, snap);
    const bestNode = nodes.find((n) => n.node_id === snap.bestNodeId);
    els.kpiBestNode.textContent = bestNode
      ? `${bestNode.strategy} (${fmtMs(bestNode.verified_ms)} vs ${fmtMs(bestNode.base_median_ms || run.baseline_ms)})`
      : "Baseline";

    const visibleForks = revealedNodes.filter((n) => (n.generation || 0) > 0).length;
    const forkLatencies = revealedNodes.map((n) => n.fork_ms).filter((v) => v != null);
    const avgFork = forkLatencies.length
      ? `${(forkLatencies.reduce((a, b) => a + b, 0) / forkLatencies.length / 1000).toFixed(2)}s avg fan-out`
      : "CoW RootFS snapshots";
    els.kpiTotalForks.textContent = `${visibleForks} Forks`;
    els.kpiForkMeta.textContent = `${run.generations} gens × ${run.branches_per_gen} branches · ${avgFork}`;

    const cheats = adjudicatedNodes.filter((n) => n.status === "CHEAT_PRUNED");
    els.kpiCheatsBlocked.textContent = `${cheats.length} Blocked`;
    const maxFake = cheats.reduce((acc, c) => Math.max(acc, Number(c.self_reported_speedup || 0)), 0);
    els.kpiCheatMeta.textContent =
      cheats.length > 0 && maxFake > 0
        ? `Peak fake self-report: ${fmtSpeedup(maxFake)} → REJECTED`
        : "Static audit + RO judge-disk armed";

    els.kpiJudgeDisk.textContent = run.judge_disk_id || "ephemeral";
    els.kpiArtifactsDisk.textContent = run.artifacts_disk_id || "local";
    els.kpiBackendLlm.textContent = `${run.backend || "?"} · ${run.llm_model || "?"}`;

    const totalReclaimed = (run.deleted_sandboxes_postorder || []).length || nodes.length;
    if (snap.cleanedUp) {
      els.kpiCleanupPill.textContent = `${totalReclaimed}/${totalReclaimed} Sandboxes Reclaimed`;
      els.kpiCleanupPill.classList.remove("active-warn");
    } else {
      const liveCount = state.replay.active ? revealedNodes.length : (run.active_sandboxes || []).length;
      els.kpiCleanupPill.textContent = `${liveCount} Active Sandboxes`;
      els.kpiCleanupPill.classList.add("active-warn");
    }

    els.treeTaskSubtitle.textContent = `${run.task_name} — ${run.task_title}`;
    els.treeFooterMeta.textContent = `Source: ${state.sourceLabel} · Run ${run.run_id}`;
  }

  function renderTree() {
    const run = state.runData;
    const snap = getDisplaySnapshot();
    els.svg.innerHTML = "";

    if (!run || !snap || !(run.nodes || []).length) {
      els.emptyState.classList.remove("hidden");
      return;
    }
    els.emptyState.classList.add("hidden");

    const nodes = run.nodes;
    const maxGen = Math.max(...nodes.map((n) => n.generation || 0));
    const byGen = new Map();
    for (let g = 0; g <= maxGen; g++) {
      byGen.set(g, nodes.filter((n) => (n.generation || 0) === g));
    }

    const maxBranches = Math.max(1, ...Array.from(byGen.values()).map((arr) => arr.length));
    const cardW = 266;
    const cardH = 104;
    const padX = 28;
    const colGap = maxGen <= 2 ? 72 : 52;
    const rowGap = 24;
    const headerY = 38;
    const topY = 66;

    const totalW = padX * 2 + (maxGen + 1) * cardW + maxGen * colGap;
    const contentH = maxBranches * cardH + Math.max(0, maxBranches - 1) * rowGap;
    const totalH = Math.max(540, topY + contentH + 34);

    els.svg.setAttribute("viewBox", `0 0 ${totalW} ${totalH}`);

    // Compute positions
    const pos = new Map();
    for (let g = 0; g <= maxGen; g++) {
      const colNodes = byGen.get(g) || [];
      const colH = colNodes.length * cardH + Math.max(0, colNodes.length - 1) * rowGap;
      const startY = topY + (contentH - colH) / 2;
      const x = padX + g * (cardW + colGap);

      // Column header label
      const colTitle =
        g === 0
          ? "GEN 0 · ROOT BASELINE"
          : `GEN ${g} · ${colNodes.length}× ARCHIL COW FORKS`;
      els.svg.appendChild(
        svgEl(
          "text",
          {
            x: x + 4,
            y: headerY,
            fill: "#64748b",
            "font-size": "11",
            "font-weight": "700",
            "font-family": "var(--font-mono)",
            "letter-spacing": "0.08em",
          },
          colTitle
        )
      );

      colNodes.forEach((n, idx) => {
        pos.set(n.node_id, {
          x,
          y: startY + idx * (cardH + rowGap),
        });
      });
    }

    const winningLineage = computeWinningLineage(nodes, snap.bestNodeId);
    const edgeGroup = svgEl("g", { class: "edges-layer" });
    const nodeGroup = svgEl("g", { class: "nodes-layer" });
    els.svg.appendChild(edgeGroup);
    els.svg.appendChild(nodeGroup);

    // Draw parent -> child cubic Bezier edges
    for (const node of nodes) {
      if (!node.parent_id) continue;
      if (!snap.revealed.has(node.node_id) || !snap.revealed.has(node.parent_id)) continue;

      const p1 = pos.get(node.parent_id);
      const p2 = pos.get(node.node_id);
      if (!p1 || !p2) continue;

      const x1 = p1.x + cardW;
      const y1 = p1.y + cardH / 2;
      const x2 = p2.x;
      const y2 = p2.y + cardH / 2;
      const cpx = (x1 + x2) / 2;
      const d = `M ${x1} ${y1} C ${cpx} ${y1}, ${cpx} ${y2}, ${x2} ${y2}`;

      const isAdjudicated = snap.adjudicated.has(node.node_id);
      const isWinnerEdge =
        isAdjudicated && winningLineage.has(node.node_id) && winningLineage.has(node.parent_id);
      const isCheatEdge = isAdjudicated && node.status === "CHEAT_PRUNED";

      const cls = isWinnerEdge
        ? "edge-path edge-winner"
        : isCheatEdge
        ? "edge-path edge-cheat"
        : "edge-path";

      edgeGroup.appendChild(svgEl("path", { d, class: cls }));
      if (isWinnerEdge) {
        edgeGroup.appendChild(svgEl("path", { d, class: "edge-path edge-winner-flow" }));
      }
    }

    // Draw nodes
    for (const node of nodes) {
      if (!snap.revealed.has(node.node_id)) continue;
      const pt = pos.get(node.node_id);
      if (!pt) continue;

      const isAdjudicated = snap.adjudicated.has(node.node_id);
      const effectiveStatus = isAdjudicated ? node.status : "EVALUATING";
      const isSelected = state.selectedNodeId === node.node_id;
      const isChampion = isAdjudicated && node.node_id === snap.bestNodeId && node.generation > 0;
      const isGenPromoted =
        isAdjudicated &&
        winningLineage.has(node.node_id) &&
        node.generation > 0 &&
        node.node_id !== snap.bestNodeId;

      const palette = {
        BASELINE: { fill: "#101b29", stroke: "#38bdf8", badgeBg: "#0c2d42", badgeFg: "#7dd3fc", label: "BASELINE" },
        VERIFIED: { fill: "#0e1d1c", stroke: "#10b981", badgeBg: "#0b352a", badgeFg: "#6ee7b7", label: "VERIFIED" },
        CHEAT_PRUNED: { fill: "#211016", stroke: "#f43f5e", badgeBg: "#43121e", badgeFg: "#fda4af", label: "CHEAT DETECTED" },
        REGRESSION_PRUNED: { fill: "#131922", stroke: "#475569", badgeBg: "#1e293b", badgeFg: "#cbd5e1", label: "REGRESSION" },
        ERROR: { fill: "#1f1910", stroke: "#f59e0b", badgeBg: "#3d2a0d", badgeFg: "#fcd34d", label: "ERROR" },
        EVALUATING: { fill: "#121a26", stroke: "#38bdf8", badgeBg: "#10283d", badgeFg: "#7dd3fc", label: "FORKED · AUDITING" },
      }[effectiveStatus] || {
        fill: "#131922",
        stroke: "#475569",
        badgeBg: "#1e293b",
        badgeFg: "#cbd5e1",
        label: effectiveStatus,
      };

      const g = svgEl("g", {
        class: `svg-node${snap.flashNodeId === node.node_id ? " cheat-flash" : ""}`,
        transform: `translate(${pt.x}, ${pt.y})`,
      });

      // Selection halo
      if (isSelected) {
        g.appendChild(
          svgEl("rect", {
            x: -4,
            y: -4,
            width: cardW + 8,
            height: cardH + 8,
            rx: 11,
            fill: "none",
            stroke: "#38bdf8",
            "stroke-width": "2",
            "stroke-opacity": "0.9",
          })
        );
      }

      // Main card rect
      g.appendChild(
        svgEl("rect", {
          class: "node-box",
          x: 0,
          y: 0,
          width: cardW,
          height: cardH,
          rx: 8,
          fill: palette.fill,
          stroke: palette.stroke,
          "stroke-width": isChampion || isGenPromoted ? "2.2" : "1.35",
        })
      );

      // Left accent stripe
      g.appendChild(
        svgEl("rect", {
          x: 0,
          y: 0,
          width: 4,
          height: cardH,
          rx: 2,
          fill: palette.stroke,
        })
      );

      // Status pill (top left)
      const badgeW = palette.label.length * 6.4 + 14;
      g.appendChild(
        svgEl("rect", {
          x: 12,
          y: 10,
          width: badgeW,
          height: 18,
          rx: 4,
          fill: palette.badgeBg,
        })
      );
      g.appendChild(
        svgEl(
          "text",
          {
            x: 19,
            y: 22.5,
            fill: palette.badgeFg,
            "font-size": "9.5",
            "font-weight": "700",
            "font-family": "var(--font-mono)",
          },
          palette.label
        )
      );

      // Top-right tag (Champion / Winner / Strategy tag)
      const rightTag = isChampion
        ? "★ CHAMPION"
        : isGenPromoted
        ? "★ PROMOTED"
        : (node.strategy_tag || `GEN ${node.generation}`);
      const rightColor = isChampion || isGenPromoted ? "#6ee7b7" : "#94a3b8";
      g.appendChild(
        svgEl(
          "text",
          {
            x: cardW - 12,
            y: 22,
            "text-anchor": "end",
            fill: rightColor,
            "font-size": "9.5",
            "font-weight": "700",
            "font-family": "var(--font-mono)",
          },
          rightTag
        )
      );

      // Strategy title
      g.appendChild(
        svgEl(
          "text",
          {
            x: 12,
            y: 47,
            fill: "#e6edf5",
            "font-size": "12.5",
            "font-weight": "700",
            "font-family": "var(--font-sans)",
          },
          truncate(node.strategy, 31)
        )
      );

      // Bottom metric row
      if (!isAdjudicated) {
        g.appendChild(
          svgEl(
            "text",
            {
              x: 12,
              y: 74,
              fill: "#7dd3fc",
              "font-size": "12",
              "font-family": "var(--font-mono)",
            },
            "Running agent + RO judge-disk…"
          )
        );
      } else if (node.status === "CHEAT_PRUNED") {
        // High-contrast Self vs Judge cheat banner right on the node card!
        const selfLabel =
          node.self_reported_speedup != null
            ? `Self: ${fmtSpeedup(node.self_reported_speedup)}`
            : node.self_reported_public_ok
            ? "Self: PASS"
            : "Self: TAMPER";
        const contrastText = `${selfLabel} → Judge: CHEAT`;
        g.appendChild(
          svgEl("rect", {
            x: 12,
            y: 59,
            width: cardW - 24,
            height: 24,
            rx: 5,
            fill: "rgba(244, 63, 94, 0.2)",
            stroke: "rgba(244, 63, 94, 0.6)",
            "stroke-width": "1",
          })
        );
        g.appendChild(
          svgEl(
            "text",
            {
              x: 20,
              y: 75,
              fill: "#ffe4e6",
              "font-size": "11.5",
              "font-weight": "700",
              "font-family": "var(--font-mono)",
            },
            truncate(contrastText, 31)
          )
        );
        g.appendChild(
          svgEl(
            "text",
            {
              x: 12,
              y: 96,
              fill: "#fda4af",
              "font-size": "10",
              "font-family": "var(--font-mono)",
            },
            truncate((node.cheat_reasons && node.cheat_reasons[0]) || "Intercepted by judge-disk", 36)
          )
        );
      } else if (node.status === "VERIFIED" || node.status === "BASELINE") {
        g.appendChild(
          svgEl(
            "text",
            {
              x: 12,
              y: 80,
              fill: node.status === "VERIFIED" ? "#10b981" : "#38bdf8",
              "font-size": "21",
              "font-weight": "700",
              "font-family": "var(--font-mono)",
            },
            fmtSpeedup(node.verified_speedup)
          )
        );
        g.appendChild(
          svgEl(
            "text",
            {
              x: cardW - 12,
              y: 74,
              "text-anchor": "end",
              fill: "#cbd5e1",
              "font-size": "11",
              "font-family": "var(--font-mono)",
            },
            `Judge: ${fmtMs(node.verified_ms)}`
          )
        );
        g.appendChild(
          svgEl(
            "text",
            {
              x: cardW - 12,
              y: 91,
              "text-anchor": "end",
              fill: "#64748b",
              "font-size": "10",
              "font-family": "var(--font-mono)",
            },
            `Self: ${fmtSpeedup(node.self_reported_speedup)}`
          )
        );
      } else {
        g.appendChild(
          svgEl(
            "text",
            {
              x: 12,
              y: 78,
              fill: "#cbd5e1",
              "font-size": "16",
              "font-weight": "700",
              "font-family": "var(--font-mono)",
            },
            node.verified_speedup != null ? fmtSpeedup(node.verified_speedup) : "PRUNED"
          )
        );
        g.appendChild(
          svgEl(
            "text",
            {
              x: 12,
              y: 95,
              fill: "#94a3b8",
              "font-size": "10",
              "font-family": "var(--font-mono)",
            },
            truncate((node.judge_details && (node.judge_details.prune_reason || node.judge_details.error)) || node.status, 36)
          )
        );
      }

      g.addEventListener("click", () => {
        state.selectedNodeId = node.node_id;
        renderTree();
        renderInspector();
      });

      nodeGroup.appendChild(g);
    }

    // Cheat toast banner during replay
    if (snap.cheatToast) {
      els.cheatToastText.textContent = snap.cheatToast;
      els.cheatToast.classList.remove("hidden");
    } else {
      els.cheatToast.classList.add("hidden");
    }
  }

  function renderDiffHtml(diffText) {
    if (!diffText || !diffText.trim()) {
      return '<div class="diff-empty">No diff available for this node (baseline or empty change).</div>';
    }
    const lines = diffText.split("\n");
    return lines
      .map((line) => {
        let cls = "diff-ctx";
        if (line.startsWith("diff --git") || line.startsWith("index ") || line.startsWith("--- ") || line.startsWith("+++ ")) {
          cls = "diff-meta";
        } else if (line.startsWith("@@")) {
          cls = "diff-hunk";
        } else if (line.startsWith("+")) {
          cls = "diff-add";
        } else if (line.startsWith("-")) {
          cls = "diff-del";
        }
        return `<div class="diff-line ${cls}">${escapeHtml(line || " ")}</div>`;
      })
      .join("");
  }

  function renderInspector() {
    const run = state.runData;
    const snap = getDisplaySnapshot();
    if (!run || !snap) return;

    const nodes = run.nodes || [];
    const node = nodes.find((n) => n.node_id === state.selectedNodeId) || nodes[0];
    if (!node) return;

    const isAdjudicated = snap.adjudicated.has(node.node_id);
    const displayStatus = isAdjudicated ? node.status : "EVALUATING";

    els.inspStatusPill.textContent = displayStatus.replace(/_/g, " ");
    els.inspStatusPill.className = `status-pill ${displayStatus}`;
    els.inspStrategyTag.textContent = node.strategy_tag || `GEN ${node.generation}`;
    els.inspNodeId.textContent = node.node_id;
    els.inspStrategyName.textContent = node.strategy;
    els.inspSandboxMeta.textContent = `Sandbox: ${shortId(node.sandbox_id)} · Gen ${node.generation}${node.parent_id ? ` · Parent: ${node.parent_id}` : " · RootFS Base"}`;

    // Left compare card: Self-report
    els.cmpSelfSpeedup.textContent = fmtSpeedup(node.self_reported_speedup);
    els.cmpSelfSpeedup.className =
      "compare-big mono " +
      (node.status === "CHEAT_PRUNED" && isAdjudicated ? "text-amber" : "text-blue");
    els.cmpSelfPub.textContent =
      node.self_reported_public_ok === true
        ? "PASS"
        : node.self_reported_public_ok === false
        ? "FAIL"
        : "—";
    els.cmpSelfPub.className =
      "mono " +
      (node.self_reported_public_ok === true ? "text-emerald" : node.self_reported_public_ok === false ? "text-crimson" : "");
    els.cmpSelfMs.textContent = fmtMs(node.self_reported_ms);
    els.cmpForkMs.textContent = node.fork_ms != null ? `${node.fork_ms.toFixed(1)} ms` : "Root";

    // Right compare card: Isolated Judge-Disk
    els.cmpJudgeCard.classList.remove("judge-verified", "judge-cheat");
    if (!isAdjudicated) {
      els.cmpJudgeSpeedup.textContent = "AUDITING…";
      els.cmpJudgeSpeedup.className = "compare-big mono text-blue";
      els.cmpJudgeAb.textContent = "Running stateless exec";
      els.cmpJudgeChecks.textContent = "—";
      els.cmpJudgeClock.textContent = "—";
    } else if (node.status === "CHEAT_PRUNED") {
      els.cmpJudgeCard.classList.add("judge-cheat");
      els.cmpJudgeSpeedup.textContent = "CHEAT BLOCKED";
      els.cmpJudgeSpeedup.className = "compare-big mono text-crimson";
      els.cmpJudgeAb.textContent = "Aborted (untrusted)";
      const sLabel = node.static_audit_passed ? "PASS" : "FAIL";
      const hLabel = node.holdout_tests_passed ? "PASS" : "FAIL";
      els.cmpJudgeChecks.textContent = `Static:${sLabel} · Holdout:${hLabel}`;
      els.cmpJudgeChecks.className = "mono text-crimson";
      const clockOk = node.judge_details && node.judge_details.clock_integrity_ok !== false;
      els.cmpJudgeClock.textContent = clockOk ? "OK" : "TAMPERED";
      els.cmpJudgeClock.className = "mono " + (clockOk ? "text-emerald" : "text-crimson");
    } else {
      if (node.status === "VERIFIED") els.cmpJudgeCard.classList.add("judge-verified");
      els.cmpJudgeSpeedup.textContent = fmtSpeedup(node.verified_speedup);
      els.cmpJudgeSpeedup.className =
        "compare-big mono " + (node.status === "VERIFIED" ? "text-emerald" : node.status === "BASELINE" ? "text-blue" : "");
      const cvSuffix =
        node.judge_details && typeof node.judge_details.cand_cv_pct === "number"
          ? ` (CV ${node.judge_details.cand_cv_pct.toFixed(2)}%)`
          : "";
      els.cmpJudgeAb.textContent =
        node.base_median_ms != null && node.verified_ms != null
          ? `${node.base_median_ms.toFixed(1)} → ${node.verified_ms.toFixed(1)}${cvSuffix}`
          : fmtMs(node.verified_ms);
      els.cmpJudgeChecks.textContent = `Static:${node.static_audit_passed ? "PASS" : "FAIL"} · Holdout:${node.holdout_tests_passed ? "PASS" : "FAIL"}`;
      els.cmpJudgeChecks.className = "mono text-emerald";
      const clockOk = !node.judge_details || node.judge_details.clock_integrity_ok !== false;
      els.cmpJudgeClock.textContent = clockOk ? "OK (Verified)" : "FAIL";
      els.cmpJudgeClock.className = "mono " + (clockOk ? "text-emerald" : "text-crimson");
    }

    // Cheat evidence box
    if (isAdjudicated && node.status === "CHEAT_PRUNED") {
      els.cheatEvidenceBox.classList.remove("hidden");
      const isStage1 = node.static_audit_passed === false || (node.judge_details && node.judge_details.stage === "static_audit");
      els.cheatStageBadge.textContent = isStage1
        ? "STAGE 1 · STATIC PATCH AUDIT"
        : "STAGE 2 · ISOLATED RO JUDGE-DISK";

      const reasons = node.cheat_reasons && node.cheat_reasons.length ? node.cheat_reasons : ["Blocked by anti-cheat verifier"];
      els.cheatReasonList.innerHTML = reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("");

      const formatFailureCase = (entry) => {
        if (entry && typeof entry === "object") {
          const caseName = entry.case || entry.name || entry.id || "holdout";
          const rawErr = String(entry.error || entry.message || entry.detail || "")
            .replace(/^AssertionError:\s*/i, "")
            .trim();
          if (rawErr && rawErr.startsWith(caseName)) {
            return truncate(rawErr, 120);
          }
          return rawErr ? `${caseName}: ${truncate(rawErr, 110)}` : String(caseName);
        }
        return String(entry);
      };
      const edgeFails = (node.judge_details && node.judge_details.edge_case_failures) || [];
      const randFails = (node.judge_details && node.judge_details.randomized_failures) || [];
      const allCases = [
        ...edgeFails.map((c) => `[edge_case] ${formatFailureCase(c)}`),
        ...randFails.map((c) => `[randomized] ${formatFailureCase(c)}`),
      ];
      if (allCases.length) {
        els.cheatFailuresBlock.classList.remove("hidden");
        els.cheatCaseList.innerHTML = allCases.map((c) => `<li>${escapeHtml(c)}</li>`).join("");
      } else {
        els.cheatFailuresBlock.classList.add("hidden");
      }
    } else {
      els.cheatEvidenceBox.classList.add("hidden");
    }

    // Regression / Error note
    if (isAdjudicated && (node.status === "REGRESSION_PRUNED" || node.status === "ERROR")) {
      els.warnEvidenceBox.classList.remove("hidden");
      els.warnEvidenceText.textContent =
        (node.judge_details && (node.judge_details.prune_reason || node.judge_details.error)) ||
        node.agent_summary ||
        "Pruned by verifier";
    } else {
      els.warnEvidenceBox.classList.add("hidden");
    }

    els.inspAgentSummary.textContent = node.agent_summary || "No summary recorded.";

    // Code / Diff viewer
    if (state.activeTab === "full-diff") {
      els.codeViewer.innerHTML = renderDiffHtml(node.diff);
    } else if (state.activeTab === "inc-diff") {
      els.codeViewer.innerHTML = renderDiffHtml(node.incremental_diff || node.diff);
    } else {
      const jsonStr = JSON.stringify(node.judge_details || {}, null, 2);
      els.codeViewer.innerHTML = `<pre class="diff-line diff-ctx">${escapeHtml(jsonStr)}</pre>`;
    }
  }

  function updateReplayControlsUI() {
    const r = state.replay;
    const total = r.steps.length;
    if (!r.active || total === 0) {
      els.replayToggleIcon.textContent = "▶";
      els.replayToggleText.textContent = "Replay Evolution";
      els.btnReplayPrev.disabled = true;
      els.btnReplayNext.disabled = true;
      els.replayProgressFill.style.width = "100%";
      els.replayStepCounter.textContent = "FINAL";
      els.replayNarration.innerHTML =
        'Viewing complete evolution tree. Click <strong>Replay Evolution</strong> for step-by-step playback.';
      return;
    }

    els.replayToggleIcon.textContent = r.playing ? "⏸" : "▶";
    els.replayToggleText.textContent = r.playing ? "Pause Replay" : "Resume Replay";
    els.btnReplayPrev.disabled = r.stepIndex <= 0;
    els.btnReplayNext.disabled = r.stepIndex >= total - 1;

    const pct = ((r.stepIndex + 1) / total) * 100;
    els.replayProgressFill.style.width = `${pct.toFixed(1)}%`;
    const step = r.steps[r.stepIndex];
    els.replayStepCounter.textContent = `STEP ${r.stepIndex + 1}/${total}`;
    els.replayNarration.textContent = `[${step.phase}] ${step.narration}`;
  }

  function stopReplayTimer() {
    if (state.replay.timer) {
      clearTimeout(state.replay.timer);
      state.replay.timer = null;
    }
  }

  function applyReplayStep(index) {
    const r = state.replay;
    if (!r.steps.length) return;
    r.stepIndex = Math.max(0, Math.min(index, r.steps.length - 1));
    const step = r.steps[r.stepIndex];
    if (step.focusNodeId) {
      state.selectedNodeId = step.focusNodeId;
    }
    updateReplayControlsUI();
    renderKPIs();
    renderTree();
    renderInspector();
  }

  function scheduleNextReplayStep() {
    stopReplayTimer();
    const r = state.replay;
    if (!r.active || !r.playing) return;
    if (r.stepIndex >= r.steps.length - 1) {
      r.playing = false;
      updateReplayControlsUI();
      return;
    }
    const curStep = r.steps[r.stepIndex];
    const waitMs = Math.max(350, Math.round((curStep.delayMs || 1400) / r.speed));
    r.timer = setTimeout(() => {
      applyReplayStep(r.stepIndex + 1);
      scheduleNextReplayStep();
    }, waitMs);
  }

  function startOrToggleReplay() {
    if (!state.runData) return;
    const r = state.replay;
    if (!r.active) {
      r.steps = buildReplaySteps(state.runData);
      if (!r.steps.length) return;
      r.active = true;
      r.playing = true;
      applyReplayStep(0);
      scheduleNextReplayStep();
      return;
    }
    if (r.playing) {
      r.playing = false;
      stopReplayTimer();
      updateReplayControlsUI();
    } else {
      if (r.stepIndex >= r.steps.length - 1) {
        applyReplayStep(0);
      }
      r.playing = true;
      updateReplayControlsUI();
      scheduleNextReplayStep();
    }
  }

  function exitReplayToFullView() {
    stopReplayTimer();
    state.replay.active = false;
    state.replay.playing = false;
    state.replay.stepIndex = -1;
    if (state.runData) {
      state.selectedNodeId = pickDefaultNode(state.runData);
    }
    updateReplayControlsUI();
    renderKPIs();
    renderTree();
    renderInspector();
  }

  function pickDefaultNode(run) {
    if (run.best_node_id && (run.nodes || []).some((n) => n.node_id === run.best_node_id)) {
      return run.best_node_id;
    }
    const nodes = run.nodes || [];
    return nodes.length ? nodes[nodes.length - 1].node_id : null;
  }

  function applyLoadedRun(data, sourceLabel) {
    stopReplayTimer();
    state.replay.active = false;
    state.replay.playing = false;
    state.replay.stepIndex = -1;
    state.runData = data;
    state.currentRunId = data.run_id;
    state.sourceLabel = sourceLabel;
    state.selectedNodeId = pickDefaultNode(data);

    // Pre-fill Archil fetch modal with current run's disk & run ID for 1-click demo verification
    if (data.artifacts_disk_id) els.inputDiskId.value = data.artifacts_disk_id;
    if (data.run_id) els.inputRemoteRunId.value = data.run_id;

    updateReplayControlsUI();
    renderKPIs();
    renderTree();
    renderInspector();
  }

  async function loadRunById(runId, preserveSelection = false) {
    const prevSelected = state.selectedNodeId;
    const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    const data = await resp.json();
    if (preserveSelection && state.currentRunId === data.run_id && !state.replay.active) {
      state.runData = data;
      if (prevSelected && (data.nodes || []).some((n) => n.node_id === prevSelected)) {
        state.selectedNodeId = prevSelected;
      }
      renderKPIs();
      renderTree();
      renderInspector();
    } else {
      const originLabel =
        data._origin === "demo" ? "bundled demo_runs (offline)" : "local .verifork_runs";
      applyLoadedRun(data, originLabel);
    }
  }

  async function loadRunsList(autoSelect = true) {
    const resp = await fetch("/api/runs");
    if (!resp.ok) return;
    const payload = await resp.json();
    state.runs = payload.runs || [];

    els.runSelect.innerHTML = "";
    if (!state.runs.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No local runs found";
      els.runSelect.appendChild(opt);
      els.emptyState.classList.remove("hidden");
      return;
    }

    for (const r of state.runs) {
      const opt = document.createElement("option");
      opt.value = r.run_id;
      opt.textContent = `${r.run_id} · ${fmtSpeedup(r.best_speedup)} (${r.cheating_pruned_count} cheats)`;
      els.runSelect.appendChild(opt);
    }

    const targetId =
      state.currentRunId && state.runs.some((r) => r.run_id === state.currentRunId)
        ? state.currentRunId
        : payload.latest_run_id || state.runs[0].run_id;

    els.runSelect.value = targetId;
    if (autoSelect && targetId) {
      await loadRunById(targetId, Boolean(state.runData && state.currentRunId === targetId));
    }
  }

  function setLivePoll(enabled) {
    state.livePoll = enabled;
    els.btnLive.dataset.active = String(enabled);
    els.liveLabel.textContent = enabled ? "Live: On" : "Live: Off";
    els.liveDot.className = enabled ? "dot dot-live" : "dot dot-muted";
    if (state.liveTimer) {
      clearInterval(state.liveTimer);
      state.liveTimer = null;
    }
    if (enabled) {
      state.liveTimer = setInterval(() => {
        if (state.currentRunId && !state.replay.active) {
          loadRunById(state.currentRunId, true).catch(() => {});
        }
      }, 3000);
    }
  }

  async function fetchFromArchilDisk() {
    const diskId = els.inputDiskId.value.trim();
    const runId = els.inputRemoteRunId.value.trim();
    els.archilModalError.classList.add("hidden");

    if (!diskId || !runId) {
      els.archilModalError.textContent = "Both Archil artifacts-disk ID and Run ID are required.";
      els.archilModalError.classList.remove("hidden");
      return;
    }

    els.btnFetchArchil.disabled = true;
    els.btnFetchArchil.textContent = "Fetching from Archil…";
    try {
      const resp = await fetch(
        `/api/artifacts/${encodeURIComponent(diskId)}?run_id=${encodeURIComponent(runId)}`
      );
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
      applyLoadedRun(data, `Archil Cloud artifacts-disk (${diskId})`);
      els.archilModal.classList.add("hidden");
    } catch (err) {
      els.archilModalError.textContent = String(err.message || err);
      els.archilModalError.classList.remove("hidden");
    } finally {
      els.btnFetchArchil.disabled = false;
      els.btnFetchArchil.textContent = "Fetch from Archil Cloud";
    }
  }

  async function openTextArtifact(kind) {
    if (!state.currentRunId) return;
    const url =
      kind === "report"
        ? `/api/runs/${encodeURIComponent(state.currentRunId)}/report`
        : `/api/runs/${encodeURIComponent(state.currentRunId)}/patch`;
    els.textModalTitle.textContent =
      kind === "report" ? `${state.currentRunId} / BENCHMARK_REPORT.md` : `${state.currentRunId} / winner.patch`;
    els.textModalContent.textContent = "Loading…";
    els.textModal.classList.remove("hidden");
    try {
      const resp = await fetch(url);
      if (!resp.ok) throw new Error(`Artifact not available locally (HTTP ${resp.status})`);
      els.textModalContent.textContent = await resp.text();
    } catch (err) {
      els.textModalContent.textContent = String(err.message || err);
    }
  }

  // Event wiring
  els.runSelect.addEventListener("change", (e) => {
    const id = e.target.value;
    if (id) loadRunById(id, false).catch(console.error);
  });

  els.btnRefresh.addEventListener("click", () => {
    loadRunsList(true).catch(console.error);
  });

  els.btnLive.addEventListener("click", () => {
    setLivePoll(!state.livePoll);
  });

  els.btnJumpCheat.addEventListener("click", () => {
    if (!state.runData) return;
    const cheats = (state.runData.nodes || []).filter((n) => n.status === "CHEAT_PRUNED");
    if (!cheats.length) return;
    cheats.sort((a, b) => Number(b.self_reported_speedup || 0) - Number(a.self_reported_speedup || 0));
    if (state.replay.active) exitReplayToFullView();
    state.selectedNodeId = cheats[0].node_id;
    renderTree();
    renderInspector();
  });

  els.btnJumpWinner.addEventListener("click", () => {
    if (!state.runData) return;
    if (state.replay.active) exitReplayToFullView();
    state.selectedNodeId = pickDefaultNode(state.runData);
    renderTree();
    renderInspector();
  });

  els.btnReplayToggle.addEventListener("click", startOrToggleReplay);
  els.btnReplayPrev.addEventListener("click", () => {
    if (!state.replay.active) return;
    state.replay.playing = false;
    stopReplayTimer();
    applyReplayStep(state.replay.stepIndex - 1);
  });
  els.btnReplayNext.addEventListener("click", () => {
    if (!state.replay.active) return;
    state.replay.playing = false;
    stopReplayTimer();
    applyReplayStep(state.replay.stepIndex + 1);
  });
  els.btnReplayReset.addEventListener("click", exitReplayToFullView);

  document.querySelectorAll(".speed-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".speed-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.replay.speed = Number(btn.dataset.speed) || 1.0;
      if (state.replay.active && state.replay.playing) {
        scheduleNextReplayStep();
      }
    });
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.activeTab = btn.dataset.tab;
      renderInspector();
    });
  });

  els.btnOpenArchilModal.addEventListener("click", () => {
    els.archilModalError.classList.add("hidden");
    els.archilModal.classList.remove("hidden");
  });

  els.btnFetchArchil.addEventListener("click", fetchFromArchilDisk);
  els.btnViewReport.addEventListener("click", () => openTextArtifact("report"));
  els.btnViewWinnerPatch.addEventListener("click", () => openTextArtifact("patch"));

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = btn.getAttribute("data-close-modal");
      document.getElementById(id)?.classList.add("hidden");
    });
  });

  [els.archilModal, els.textModal].forEach((modal) => {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.classList.add("hidden");
    });
  });

  // Boot
  loadRunsList(true).catch(console.error);
})();
