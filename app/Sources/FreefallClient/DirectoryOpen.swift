import ApplicationServices
import Foundation
import FreefallCore

extension Executor {
    struct DirectoryHit {
        let pid: pid_t
        let frame: CGRect
        let enabled: Bool
        let stillMatches: () -> Bool
        var select: (() -> Bool)? = nil
        var readyForKeys: (() -> Bool)? = nil
        let open: () -> AXError
    }

    static func directoryAction(_ actions: [String], isDirectory: Bool) -> String? {
        guard isDirectory else { return nil }
        return actions.first { $0 == "AXOpen" || $0 == "AXOpenFinderItem" }
    }

    // Only the exact list item can supply the action. Never open its URL
    // ourselves or search a different window by filename.
    static func directoryHit(pid: pid_t, point: CGPoint) -> DirectoryHit? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.15)
        guard let hit = app.element(at: point), hit.pid == pid, hit.role == kAXTextFieldRole,
              let cell = hit.parent, cell.role == kAXCellRole,
              let row = cell.parent, row.role == kAXRowRole,
              let list = row.parent, list.pid == pid, [kAXTableRole, kAXOutlineRole].contains(list.role),
              let window = hit.node(kAXWindowAttribute), let frame = hit.frame,
              let url = hit.attr(kAXURLAttribute) as? URL, url.isFileURL,
              let action = directoryAction(hit.actions, isDirectory: url.hasDirectoryPath) else { return nil }
        // An AX open action can operate on the selection. Never pass it a
        // second item, or treat a focused filename editor as a selected row.
        func selectedAlone() -> Bool {
            guard let rows = list.attr(kAXSelectedRowsAttribute) as? [AXUIElement], rows.count == 1 else { return false }
            return CFEqual(rows[0], row.element)
        }
        guard selectedAlone() || list.isSettable(kAXSelectedRowsAttribute) else { return nil }
        return DirectoryHit(pid: pid, frame: frame, enabled: hit.enabled, stillMatches: {
            guard let current = app.element(at: point), CFEqual(current.element, hit.element),
                  current.pid == pid, current.enabled, current.frame?.contains(point) == true,
                  let currentWindow = current.node(kAXWindowAttribute), CFEqual(currentWindow.element, window.element),
                  current.attr(kAXURLAttribute) as? URL == url else { return false }
            return true
        }, select: {
            if selectedAlone() { return true }
            guard list.set(kAXSelectedRowsAttribute, [row.element] as CFArray) else { return false }
            return selectedAlone()
        }, readyForKeys: {
            // Read the shared application's own focus, never the system-wide
            // foreground app. An inline filename editor must not receive keys.
            guard let front = app.node(kAXFocusedWindowAttribute), CFEqual(front.element, window.element),
                  let focus = app.focused, focus.pid == pid,
                  CFEqual(focus.element, list.element) || CFEqual(focus.element, row.element) else { return false }
            return selectedAlone()
        }, open: {
            guard selectedAlone() else { return .cannotComplete }
            return AXUIElementPerformAction(hit.element, action as CFString)
        })
    }

    struct DirectorySelection {
        let valid: (ProcessIdentity) -> Bool
    }

    // AX focus on a filename is not row selection. Bind the exact row only
    // after reading it back. Never repair a changed selection during a chord.
    func selectDirectory(_ hit: DirectoryHit, at point: CGPoint, target: ProcessIdentity,
                         planned: [OSEvent]) -> ExecOutcome {
        func matches(_ executor: Executor) -> Bool {
            !executor.cancelled && hit.stillMatches() && executor.boundTarget() == target
                && executor.targetAlive(target) && !executor.cancelled
        }
        guard hit.pid == target.pid, hit.frame.contains(point), hit.enabled, matches(self) else {
            return ExecOutcome(ok: false, error: "stale_target", via: "none")
        }
        let start = clock.now()
        guard hit.select?() == true, matches(self) else {
            return ExecOutcome(ok: false, error: "selection_unverified", via: "ax-value", cursor: point)
        }
        let proof = DirectorySelection { [weak self] current in
            guard let self, current == target, self.clock.now() - start <= 5,
                  matches(self), hit.readyForKeys?() == true else { return false }
            return !self.cancelled
        }
        guard bindDirectorySelection(proof) else {
            return ExecOutcome(ok: false, error: "selection_unverified", via: "ax-value", cursor: point)
        }
        return ExecOutcome(ok: true, via: "ax-value", postedAt: start, planned: planned, cursor: point)
    }

    func openDirectory(at point: CGPoint, target: ProcessIdentity, planned: [OSEvent],
                       lookup: (pid_t, CGPoint) -> DirectoryHit? = Executor.directoryHit) -> ExecOutcome? {
        guard let hit = lookup(target.pid, point) else { return nil }
        guard hit.pid == target.pid, hit.frame.contains(point), !cancelled,
              hit.stillMatches(), boundTarget() == target, targetAlive(target), !cancelled else {
            return ExecOutcome(ok: false, error: "stale_target", via: "none")
        }
        guard hit.enabled else { return ExecOutcome(ok: false, error: "element_disabled", via: "none") }
        if let select = hit.select {
            guard select() else {
                return ExecOutcome(ok: false, error: "selection_unverified", via: "ax-value", cursor: point)
            }
            guard !cancelled, hit.stillMatches(), boundTarget() == target, targetAlive(target), !cancelled else {
                return ExecOutcome(ok: false, error: "stale_target", via: "none", cursor: point)
            }
        }
        let start = clock.now()
        let result = hit.open()
        // A timeout can mean that the directory already opened. No second click.
        if result == .actionUnsupported && hit.select == nil { return nil }
        return ExecOutcome(ok: result == .success, error: result == .success ? nil : "press_unverified",
                           via: "ax-press", postedAt: start, planned: planned, cursor: point)
    }
}
