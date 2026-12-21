import ApplicationServices
import Foundation
import FreefallCore

extension Executor {
    struct FileRowHit {
        let pid: pid_t
        let frame: CGRect
        let enabled: Bool
        let stillMatches: () -> Bool
        let select: () -> Bool
        let readyForKeys: () -> Bool
    }

    static func isFileRow(_ url: URL, actions: [String]) -> Bool {
        url.isFileURL && actions.contains { $0 == "AXOpen" || $0 == "AXOpenFinderItem" }
    }

    // Only the exact list item can supply the action. Never open its URL
    // ourselves or search a different window by filename.
    static func fileRowHit(pid: pid_t, point: CGPoint, expected: AXNode? = nil) -> FileRowHit? {
        let app = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(app.element, 0.15)
        guard let hit = app.element(at: point), hit.pid == pid, hit.role == kAXTextFieldRole,
              expected.map({ CFEqual($0.element, hit.element) }) ?? true,
              let cell = hit.parent, cell.role == kAXCellRole,
              let row = cell.parent, row.role == kAXRowRole,
              let list = row.parent, list.pid == pid, [kAXTableRole, kAXOutlineRole].contains(list.role),
              let window = hit.node(kAXWindowAttribute), let frame = hit.frame,
              let url = hit.attr(kAXURLAttribute) as? URL, isFileRow(url, actions: hit.actions) else { return nil }
        // An AX open action can operate on the selection. Never pass it a
        // second item, or treat a focused filename editor as a selected row.
        func selectedAlone() -> Bool {
            guard let rows = list.attr(kAXSelectedRowsAttribute) as? [AXUIElement], rows.count == 1 else { return false }
            return CFEqual(rows[0], row.element)
        }
        return FileRowHit(pid: pid, frame: frame, enabled: hit.enabled, stillMatches: {
            guard let current = app.element(at: point), CFEqual(current.element, hit.element),
                  current.pid == pid, current.enabled, current.frame?.contains(point) == true,
                  let currentWindow = current.node(kAXWindowAttribute), CFEqual(currentWindow.element, window.element),
                  current.attr(kAXURLAttribute) as? URL == url else { return false }
            return true
        }, select: {
            if selectedAlone() { return true }
            guard list.isSettable(kAXSelectedRowsAttribute) else { return false }
            list.set(kAXSelectedRowsAttribute, [row.element] as CFArray)
            return selectedAlone()
        }, readyForKeys: {
            // Read the shared application's own focus, never the system-wide
            // foreground app. An inline filename editor must not receive keys.
            guard let front = app.node(kAXFocusedWindowAttribute), CFEqual(front.element, window.element),
                  let focus = app.focused, focus.pid == pid,
                  CFEqual(focus.element, list.element) || CFEqual(focus.element, row.element) else { return false }
            return selectedAlone()
        })
    }

    struct FileRowSelection {
        let valid: (ProcessIdentity) -> Bool
    }

    // AX focus on a filename is not row selection. Bind the exact row only
    // after reading it back. Never repair a changed selection during a chord.
    func selectFileRow(_ hit: FileRowHit, at point: CGPoint, target: ProcessIdentity,
                         planned: [OSEvent]) -> ExecOutcome {
        func matches(_ executor: Executor) -> Bool {
            !executor.cancelled && hit.stillMatches() && executor.boundTarget() == target
                && executor.targetAlive(target) && !executor.cancelled
        }
        guard hit.pid == target.pid, hit.frame.contains(point), hit.enabled, matches(self) else {
            return ExecOutcome(ok: false, error: "stale_target", via: "none")
        }
        let start = clock.now()
        guard hit.select(), matches(self) else {
            return ExecOutcome(ok: false, error: "selection_unverified", via: "ax-value",
                               observed: ["ax_result": "selection_unverified"], cursor: point)
        }
        let proof = FileRowSelection { [weak self] current in
            guard let self, current == target, self.clock.now() - start <= 5,
                  matches(self), hit.readyForKeys() else { return false }
            return !self.cancelled
        }
        guard bindFileRowSelection(proof) else {
            return ExecOutcome(ok: false, error: "selection_unverified", via: "ax-value",
                               observed: ["ax_result": "selection_unverified"], cursor: point)
        }
        return ExecOutcome(ok: true, via: "ax-value", postedAt: start,
                           observed: ["front": frontmostPID() == target.pid ? "1" : "0", "ax_result": "selected"],
                           planned: planned, cursor: point)
    }
}
