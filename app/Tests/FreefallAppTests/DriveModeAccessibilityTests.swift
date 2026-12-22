import AppKit
import FreefallCore
import SwiftUI
import Testing
@testable import FreefallApp

@MainActor
@Test func driveButtonDescribesOnlyTheActionItCanTake() throws {
    for (allowed, canOpen) in [(false, true), (false, false), (true, true), (true, false)] {
        var mode = InputMode.background
        var openings = 0
        let lockedAction: (() -> Void)? = canOpen ? { openings += 1 } : nil
        let rail = ModeRail(mode: Binding(get: { mode }, set: { mode = $0 }),
                            driveAllowed: allowed, lockedAction: lockedAction)
            .environment(\.accessibilityEnabled, true)
            .frame(width: 460, height: 52)
        let host = NSHostingView(rootView: rail)
        host.frame = CGRect(x: 0, y: 0, width: 460, height: 52)
        host.layoutSubtreeIfNeeded()
        var buttons = [String: AnyObject]()
        func visit(_ node: AnyObject) {
            if node.accessibilityRole?() == .button { buttons[node.accessibilityLabel?() ?? ""] = node }
            for child in node.accessibilityChildren?() ?? [] { visit(child as AnyObject) }
        }
        visit(host)
        let label = allowed ? InputMode.drive.title : tr("前台已锁定", "Drive is locked")
        let drive = try #require(buttons[label])
        let opens = tr("打开“安全”设置，不会切换模式", "Opens Safety settings without switching modes")
        let disabled = tr("请先在安全设置中允许前台控制", "Enable Drive in Safety settings first")
        #expect(drive.accessibilityHelp?() == (allowed ? InputMode.drive.note : canOpen ? opens : disabled))
        #expect(drive.isAccessibilityEnabled?() == (allowed || canOpen))
        for other in InputMode.allCases where other != .drive {
            #expect(buttons[other.title]?.accessibilityHelp?() == other.note)
        }
        // Only the local binding and counter above can change. No windows or OS input.
        #expect(host.window == nil)
        _ = drive.accessibilityPerformPress?()
        #expect(mode == (allowed ? .drive : .background))
        #expect(openings == (!allowed && canOpen ? 1 : 0))
    }
}
