import AppKit
import FreefallCore
import SwiftUI
import Testing
@testable import FreefallApp

@Test func SettingsNavigationKeepsLegacyDestinationsInFourSections() {
    typealias Pane = SettingsView.Pane
    #expect(Pane.sections == [.general, .models, .privacy, .about])
    #expect(Pane.allCases.allSatisfy { Pane.sections.contains($0.section) })
    #expect(Pane.shortcuts.section == .general)
    #expect(Pane.voice.section == .models)
    #expect(Pane.safety.section == .privacy)
    #expect(Pane.sections.allSatisfy { $0.section == $0 })
    #expect(Pane.sections.flatMap(\.destinations).map(\.rawValue) ==
            ["General", "Shortcuts", "Models", "Voice", "Privacy", "Safety", "About"])
    for pane in Pane.allCases {
        #expect(pane.destinations == pane.section.destinations)
    }
}

@MainActor
@Test func SettingsNavigationShowsOnlyTheSelectedSharingScope() {
    let state = onboardingState()
    state.captureMode = .app
    state.privateApp = "  "
    #expect(state.sharingScope == tr("请选择要共享的应用", "Choose an app to share"))
    state.privateApp = "Notes"
    #expect(state.sharingScope == tr("仅共享「Notes」", "Share only Notes"))
    state.captureMode = .screen
    #expect(state.sharingScope == tr("整个屏幕", "Entire screen"))
}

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
