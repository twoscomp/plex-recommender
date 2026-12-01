// Draws /api/graph with Cytoscape + dagre (vendored; nothing from a CDN). Picks, and seeds that were
// earlier picks, link to their why page. Text goes in with textContent only.
(function () {
  const box = document.getElementById("graph");
  const note = document.getElementById("graph-note");
  const say = (t) => { if (note) note.textContent = t; };
  if (!box || typeof cytoscape === "undefined") { say("The graph library didn't load."); return; }
  const css = getComputedStyle(document.documentElement);
  const fg = css.getPropertyValue("--fg").trim() || "#1d1d1f";
  const accent = css.getPropertyValue("--accent").trim() || "#b4561e";
  const muted = css.getPropertyValue("--muted").trim() || "#6e6e73";
  fetch(box.dataset.src, { headers: { "Accept": "application/json" } })
    .then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then((g) => {
      const notes = [];
      if (!g.nodes.length) notes.push("Nothing to show: this run added no picks.");
      if (g.truncated) notes.push("Trimmed to stay readable: the least important seeds (and older later picks) are hidden.");
      if (g.more_feeds) notes.push(g.more_feeds + " more later picks fed by these aren't shown.");
      (g.runs || []).forEach((r) => (r.gaps || []).forEach((x) => notes.push("Run " + r.run_id + ": " + x)));
      say(notes.join(" "));
      if (!g.nodes.length) return;
      const cy = cytoscape({
        container: box,
        elements: { nodes: g.nodes, edges: g.edges },
        layout: { name: typeof cytoscapeDagre !== "undefined" ? "dagre" : "breadthfirst", rankDir: "LR", nodeSep: 12, rankSep: 60 },
        style: [
          { selector: "node", style: { "label": "data(label)", "font-size": 11, "color": fg, "text-valign": "center",
              "text-halign": "right", "text-margin-x": 4, "width": 12, "height": 12, "background-color": muted } },
          { selector: 'node[kind = "pick"]', style: { "background-color": accent, "width": 16, "height": 16, "font-weight": "bold" } },
          { selector: 'node[kind = "viewer"]', style: { "shape": "round-rectangle" } },
          { selector: 'node[kind = "outcome"]', style: { "shape": "diamond" } },
          { selector: "node[?was_pick]", style: { "border-width": 2, "border-color": accent } },
          { selector: "edge", style: { "width": 1, "line-color": muted, "target-arrow-shape": "triangle",
              "target-arrow-color": muted, "curve-style": "bezier", "opacity": 0.7 } },
          { selector: 'edge[kind = "feeds"]', style: { "line-color": accent, "target-arrow-color": accent, "width": 2, "line-style": "dashed" } },
          { selector: 'edge[kind = "answered"]', style: { "label": "data(answer)", "font-size": 9, "color": muted } },
        ],
      });
      if (g.focus) { const f = cy.getElementById(g.focus); f.style({ "border-width": 3, "border-color": fg }); cy.center(f); }
      cy.on("tap", "node[href]", (e) => { window.location.href = e.target.data("href"); });
    })
    .catch((err) => say("The graph couldn't be loaded (" + err.message + ")."));
})();
