import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

@Suite struct ControlTests {
    @Test func localControlsOnlyExposeNamesAndGeometry() throws {
        var field = AXElementInfo(role: "AXSearchField", title: "搜索", id: "internal", value: "private", x: 10, y: 20, w: 90, h: 20)
        let item = try #require(VisibleControls.label(field))
        #expect(item.title == "搜索")
        #expect(item.value == nil && item.id == nil)
        field.enabled = false
        #expect(VisibleControls.label(field) == nil)
        field.enabled = true
        field.layer = "dialog"
        #expect(VisibleControls.label(field) == nil)
        field.layer = nil
        field.role = "AXSecureTextField"
        #expect(VisibleControls.label(field) == nil)
    }
}
