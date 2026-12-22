import AppKit
import SwiftUI
import Testing
@testable import FreefallApp

@MainActor
@Test func seedPickerKeepsOneSelectableMenuItemPerRunningApp() throws {
    guard #available(macOS 14.4, *) else { return }
    // AppKit dispatches the synthetic menu action via NSApp. No windows or system input.
    _ = NSApplication.shared
    let prompt = "选择正在运行的应用"
    let apps = ["备忘录", "访达", "Safari"]
    var selection = ""

    func menuForSelection() throws -> NSMenu {
        // Each host is a new SwiftUI render. Build its binding from the current
        // selection instead of reusing the first host's cached initial value.
        let binding = Binding(get: { selection }, set: { selection = $0 })
        let picker = Picker("应用", selection: binding) {
            Text(prompt).tag("")
            ForEach(apps, id: \.self) { Text($0).tag($0) }
        }
        .seedPicker("应用", value: selection.isEmpty ? prompt : selection)
        .buttonStyle(SeedSecondaryButton()).toggleStyle(SeedSwitch())
        let host = NSHostingMenu(rootView: picker)
        host.update()
        let menu = try #require(host.items.first?.submenu)
        menu.update()
        let items = menu.items.filter { !$0.isSeparatorItem }
        #expect(items.map(\.title) == [prompt] + apps)
        #expect(items.allSatisfy { $0.isEnabled })
        #expect(items.filter { $0.state == .on }.map(\.title) == [selection.isEmpty ? prompt : selection])
        return menu
    }

    let menu = try menuForSelection()
    let index = try #require(menu.items.firstIndex { $0.title == "访达" })
    menu.performActionForItem(at: index)
    #expect(selection == "访达")
    _ = try menuForSelection()
}
