// Skrypt ładowany do KWin na czas życia aplikacji. W Wayland klient nie może sam ustawić
// pozycji, warstwy ani fokusu okna, więc robi to kompozytor — tylko dla okien naszego procesu.
const SERVICE = "@SERVICE@", PATH = "@PATH@", PID = @PID@;
const TITLES = @TITLES@;

function roleOf(w) {
    if (!w || w.pid !== PID) return null;
    for (const role in TITLES) if (String(w.caption).indexOf(TITLES[role]) === 0) return role;
    return null;
}
function outputs() { return workspace.screens || []; }
function contains(r, x, y) { return x >= r.x && x < r.x + r.width && y >= r.y && y < r.y + r.height; }
function area(output, w) {
    return output ? workspace.clientArea(KWin.PlacementArea, output, workspace.currentDesktop) : workspace.clientArea(KWin.PlacementArea, w);
}
function place(w, s) {
    let g = s.geometry, out = null;
    if (g) out = outputs().find(o => contains(o.geometry, g[0] + g[2] / 2, g[1] + g[3] / 2)) || null;
    if (g && outputs().length && !out) g = null; // monitor odłączony: wracamy na aktywny ekran
    if (!g && s.output) out = outputs().find(o => o.name === s.output) || null; // monitor wybrany w ustawieniach
    const a = area(out || workspace.activeScreen, w);
    const width = Math.min(g ? g[2] : s.size[0], a.width), height = Math.min(g ? g[3] : s.size[1], a.height);
    let x = g ? g[0] : a.x + (s.dock ? a.width - width - 24 : (a.width - width) / 2);
    let y = g ? g[1] : a.y + (s.dock ? 48 : (a.height - height) / 2);
    x = Math.max(a.x, Math.min(x, a.x + a.width - width));
    y = Math.max(a.y, Math.min(y, a.y + a.height - height));
    w.frameGeometry = { x: Math.round(x), y: Math.round(y), width: Math.round(width), height: Math.round(height) };
}
function apply(w) {
    const role = roleOf(w);
    if (!role) return;
    callDBus(SERVICE, PATH, SERVICE, "WindowState", role, function (raw) {
        const s = JSON.parse(raw);
        w.keepAbove = s.above;
        w.skipTaskbar = w.skipPager = w.skipSwitcher = s.skip;
        if (s.place && !w.fullScreen) place(w, s);
        if (s.activate) {
            if (workspace.raiseWindow) workspace.raiseWindow(w);
            if ("activeWindow" in workspace) workspace.activeWindow = w; else workspace.activeClient = w;
        }
    });
}
function report(w) {
    const role = roleOf(w), g = w.frameGeometry;
    if (role && !w.fullScreen) callDBus(SERVICE, PATH, SERVICE, "WindowGeometry", role, JSON.stringify([g.x, g.y, g.width, g.height]));
}
function watch(w) {
    if (!roleOf(w)) return;
    const done = w.interactiveMoveResizeFinished || w.clientFinishUserMovedResized;
    if (done) done.connect(function () { report(w); });
    apply(w);
}
(workspace.windowList ? workspace.windowList() : workspace.clientList()).forEach(watch);
(workspace.windowAdded || workspace.clientAdded).connect(watch);
