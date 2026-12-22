import AppKit
import FreefallCore

/// A single-use reference to one visible row, never a new session-wide input target.
/// Only the hit rectangle and opaque token leave the Mac.
final class ScreenDirectory {
    let token = "dir_" + UUID().uuidString
    let target: ProcessIdentity
    let window: AXNode
    let number: Int
    let row: ElementEntry<AXNode>
    let url: URL
    let mapping: Mapping
    let gesture: String
    let backend: Executor
    let point: CGPoint
    private var selected = false
    private var consumed = false

    init(target: ProcessIdentity, window: AXNode, number: Int, row: ElementEntry<AXNode>, url: URL,
         mapping: Mapping, gesture: String, point: CGPoint, backend: Executor) {
        self.target = target
        self.window = window
        self.number = number
        self.row = row
        self.url = url
        self.mapping = mapping
        self.gesture = gesture
        self.point = point
        self.backend = backend
    }

    static func permits(_ command: Command, mode: InputMode, gesture: String, selected: Bool) -> Bool {
        guard ["open", "double", "shortcut"].contains(gesture) else { return false }
        if mode == .guide {
            if case .pointAt = command { return true }
            return false
        }
        if gesture != "shortcut" { return Executor.isFolderGesture(command) }
        switch command {
        case .click(_, _, .left, 1): return !selected
        case .press(let keys): return selected && keys.count == 2 && Executor.chordKeys(keys) == ["cmd", "o"]
        default: return false
        }
    }

    static func document(_ window: AXNode) -> URL? {
        let attribute = window.attr(kAXDocumentAttribute)
        if let url = attribute as? URL, url.isFileURL { return url.standardizedFileURL }
        guard let value = attribute as? String,
              let url = URL(string: value), url.isFileURL else { return nil }
        return url.standardizedFileURL
    }

    static func matches(_ target: URL, document: URL?, title: String, children: [URL]) -> Bool {
        let path = target.standardizedFileURL.path
        if let document { return document.isFileURL && document.standardizedFileURL.path == path }
        return title == target.lastPathComponent && children.contains {
            $0.isFileURL && $0.deletingLastPathComponent().standardizedFileURL.path == path
        }
    }

    // Some file browsers omit AXDocument. A title or a selection alone is
    // insufficient. Require a direct child in the same window's visible list.
    static func visibleChildren(_ window: AXNode) -> [URL] {
        var queue = [window], urls: [URL] = []
        let start = ProcessInfo.processInfo.systemUptime
        while let node = queue.popLast(), urls.count < 8, ProcessInfo.processInfo.systemUptime - start < 0.3 {
            if node.role == kAXTextFieldRole {
                if !node.isSecure, let url = node.attr(kAXURLAttribute) as? URL,
                   Executor.isFileRow(url, actions: node.actions) { urls.append(url) }
            } else { queue += listChildren(node, role: node.role) }
        }
        return urls
    }

    static func listChildren(_ node: AXNode, role: String) -> [AXNode] {
        if role == kAXTableRole || role == kAXOutlineRole {
            if let rows = node.attr(kAXVisibleRowsAttribute) as? [AXUIElement], !rows.isEmpty {
                return rows.map(AXNode.init)
            }
            return node.children
        }
        return [kAXWindowRole, kAXGroupRole, kAXSplitGroupRole, kAXScrollAreaRole,
                kAXRowRole, kAXCellRole, "AXLayoutArea", "AXLayoutItem"].contains(role) ? node.children : []
    }

    static func key(_ text: String) -> String {
        text.precomposedStringWithCanonicalMapping.lowercased()
            .replacingOccurrences(of: "(?<=[一-鿿]) +(?=[a-z])|(?<=[a-z]) +(?=[一-鿿])",
                                  with: "", options: .regularExpression)
    }

    // Two disjoint standard windows have an unambiguous spatial relationship.
    // Never infer a side from the only row whose name happens to match.
    static func sideMatches(_ side: String, _ bounds: CGRect, _ frames: [CGRect]) -> Bool {
        guard frames.count == 2, frames.contains(bounds), let other = frames.first(where: { $0 != bounds }),
              !bounds.isEmpty, !other.isEmpty else { return false }
        switch side {
        case "left": return bounds.maxX <= other.minX
        case "right": return bounds.minX >= other.maxX
        case "top": return bounds.maxY <= other.minY
        case "bottom": return bounds.minY >= other.maxY
        default: return false
        }
    }

    private var positionValid: () -> Bool = { true }

    /// Limit traversal to lists in on-screen, standard directory windows.
    /// No document contents, offscreen rows or secure text fields are collected.
    static func find(_ names: [String], gesture: String, mapping: Mapping, backend: Executor,
                     bound: ProcessIdentity?, side: String?, appName: String?, valid: @escaping () -> Bool) -> (ScreenDirectory?, String) {
        if let appName, appName.isEmpty || appName.count > 100 || key(appName).isEmpty { return (nil, "stale") }
        guard !names.isEmpty, names.count <= 3,
              names.allSatisfy({ !$0.isEmpty && $0.count <= 255 && !$0.contains("/") }),
              ["open", "double", "shortcut"].contains(gesture),
              let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                        kCGNullWindowID) as? [[String: Any]] else { return (nil, "stale") }
        let keys = Set(names.map(key))
        let own = ProcessInfo.processInfo.processIdentifier
        let display = mapping.display
        let area = CGRect(x: display.x, y: display.y, width: display.widthPt, height: display.heightPt)
        var match: ScreenDirectory?
        var blocked = false
        let start = ProcessInfo.processInfo.systemUptime
        for w in windows {
            guard (w[kCGWindowLayer as String] as? Int) == 0, let pid = w[kCGWindowOwnerPID as String] as? Int32,
                  pid != own, bound == nil || bound?.pid == pid, let number = w[kCGWindowNumber as String] as? Int,
                  let dict = w[kCGWindowBounds as String] as? NSDictionary,
                  let bounds = CGRect(dictionaryRepresentation: dict), bounds.intersects(area),
                  let app = NSRunningApplication(processIdentifier: pid), let identifier = app.bundleIdentifier,
                  let identity = ProcessIdentity.of(pid), bound == nil || bound == identity else { continue }
            guard valid(), ProcessInfo.processInfo.systemUptime - start < 1.8 else { return (nil, "stale") }
            if let appName {
                let bundleName = app.bundleURL?.deletingPathExtension().lastPathComponent
                guard [app.localizedName, bundleName].compactMap({ $0 }).map(key).contains(key(appName)) else { continue }
            }
            let root = AXNode.application(pid: pid)
            AXUIElementSetMessagingTimeout(root.element, 0.1)
            let candidates = root.windows.filter { $0.frame == bounds && $0.subrole == kAXStandardWindowSubrole }
            guard candidates.count == 1, let win = candidates.first else { continue }
            func inPosition() -> Bool {
                guard let side else { return true }
                let frames = root.windows.filter { $0.subrole == kAXStandardWindowSubrole }
                    .compactMap { $0.frame }.filter { $0.intersects(area) }
                return win.frame == bounds && sideMatches(side, bounds, frames)
            }
            guard inPosition() else { continue }
            var queue = [win]
            var visited = 0
            while let node = queue.popLast() {
                visited += 1
                guard visited < 4000, valid(), ProcessInfo.processInfo.systemUptime - start < 1.8 else { return (nil, "stale") }
                let role = node.role
                if role == kAXTextFieldRole {
                    guard !node.isSecure, let f = node.frame, bounds.intersects(f),
                          let pixel = mapping.toShot(f.midX, f.midY),
                          let name = node.value, keys.contains(key(name)),
                          let url = node.attr(kAXURLAttribute) as? URL,
                          Executor.openAction(url, name: name, actions: node.actions) != nil else { continue }
                    let center = CGPoint(x: f.midX, y: f.midY)
                    guard let snap = ElementReader.snapshot(node), snap.enabled,
                          Executor.folderReceiver(center, target: pid) == number,
                          Executor.fileRowHit(pid: pid, point: center, expected: node, folderName: name) != nil
                    else { blocked = true; continue }
                    if match != nil { return (nil, "ambiguous") }
                    let info = AXElementInfo(role: role, value: name, x: pixel.x, y: pixel.y, w: 1, h: 1, n: 1)
                    let entry = ElementEntry(info: info, actionable: true, snapshot: snap, ref: node)
                    let scoped = Executor(mode: backend.mode, targetApp: identifier, poster: backend.poster, clock: backend.clock)
                    scoped.boundTarget = {
                        guard valid(), ProcessIdentity.of(pid) == identity else { return nil }
                        return identity
                    }
                    match = ScreenDirectory(target: identity, window: win, number: number, row: entry, url: url,
                                            mapping: mapping, gesture: gesture, point: center, backend: scoped)
                    match?.positionValid = inPosition
                } else { queue += listChildren(node, role: role) }
            }
        }
        guard let match else { return (nil, blocked ? "blocked" : "missing") }
        if blocked { return (nil, "ambiguous") }
        if backend.mode == .drive && Apps.frontmost?.processIdentifier != match.target.pid { return (nil, "not_front") }
        return (match, "ready")
    }

    var wireRow: AXElementInfo {
        var info = row.info
        info.value = nil
        return info
    }

    // A different concrete path can be a transient selection, or the wrong
    // directory. Wait for navigation, but never override it with a visual guess.
    static func readbackStatus(_ target: URL, document: URL?, title: String, children: [URL]) -> String {
        if matches(target, document: document, title: title, children: children) { return "opened" }
        if document != nil || !children.isEmpty || (!title.isEmpty && title != target.lastPathComponent) {
            return "pending"
        }
        return "missing"
    }

    func readback() -> String {
        guard backend.boundTarget() == target, let rect = window.frame,
              let info = CGWindowListCopyWindowInfo(.optionIncludingWindow, CGWindowID(number)) as? [[String: Any]],
              let w = info.first, w[kCGWindowOwnerPID as String] as? Int32 == target.pid,
              let bounds = w[kCGWindowBounds as String] as? NSDictionary,
              CGRect(dictionaryRepresentation: bounds) == rect, w[kCGWindowIsOnscreen as String] as? Bool == true
        else { return "stale" }
        let doc = Self.document(window)
        let title = window.title
        let children = doc == nil && title == url.lastPathComponent ? Self.visibleChildren(window) : []
        return Self.readbackStatus(url, document: doc, title: title, children: children)
    }

    /// Called on the serial input queue. A failed or unknown open is never retried.
    func perform(_ command: Command) -> ExecOutcome {
        let refused = ExecOutcome(ok: false, error: "stale_target", via: "none")
        guard !consumed, positionValid(), Self.permits(command, mode: backend.mode, gesture: gesture, selected: selected),
              backend.boundTarget() == target, Executor.folderReceiver(point, target: target.pid) == number,
              row.ref.attr(kAXURLAttribute) as? URL == url, let hit = Executor.boundFolderHit(row, pid: target.pid, point: point),
              let current = row.ref.node(kAXWindowAttribute), CFEqual(current.element, window.element),
              backend.mode != .drive || Apps.frontmost?.processIdentifier == target.pid else { return refused }
        if let p = command.point {
            let xy = mapping.toGlobal(Double(p.x), Double(p.y))
            guard hit.frame.contains(CGPoint(x: xy.x, y: xy.y)) else { return refused }
        }
        consumed = true
        if gesture == "shortcut", !selected, backend.mode != .guide {
            let outcome = backend.mode == .dryRun ? backend.execute(command, mapping: mapping)
                : backend.selectFileRow(hit, at: point, target: target, planned: [])
            selected = outcome.ok
            consumed = !selected
            return outcome
        }
        let native = backend.mode == .drive || (backend.mode == .background && gesture == "open")
        return backend.execute(command, mapping: mapping, folder: native && Executor.isFolderGesture(command) ? row : nil)
    }
}
