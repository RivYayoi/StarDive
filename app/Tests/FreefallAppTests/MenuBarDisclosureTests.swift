import FreefallCore
import Testing
@testable import FreefallApp

@MainActor @Test func aMenuRefreshUsesOneRecipientListAndTheNextReadsAgain() {
    let state = onboardingState()
    state.status = .connected
    state.captureMode = .screen
    state.label = .thinking
    var requests: [Bool] = []
    func recipients(_ live: Bool) -> [String] {
        requests.append(live)
        return requests.count == 1 ? ["DeepSeek"] : ["OpenAI"]
    }

    let first = state.menuBarText(recipients: recipients)
    #expect(requests == [false])
    #expect(first.title.contains("DeepSeek") && first.detail.contains("DeepSeek"))
    state.live = true
    let next = state.menuBarText(recipients: recipients)
    #expect(requests == [false, true])
    #expect(next.title.contains("OpenAI") && next.detail.contains("OpenAI"))
    #expect(!next.title.contains("DeepSeek") && !next.detail.contains("DeepSeek"))
    #expect(state.menuBarAccessibilityLabel(sending: next.detail).hasSuffix(next.detail))
    state.status = .off
    #expect(!state.menuBarAccessibilityLabel(sending: next.detail).contains(next.detail))
}

@Test func raixisDisclosesTheReportedHostIndependentlyOfASavedLocalAddress() {
    var lookups: [String] = []
    func recipients(_ saved: String?) -> [String] {
        Disclosure.recipients(provider: RaixisAccount.providerName, liveProvider: nil, openAIKey: false,
                              localBaseURL: saved, brainSpecs: ["ollama:fixture", "off"],
                              baseURL: { vendor in
                                  lookups.append(vendor)
                                  return "https://reported.example.test"
                              })
    }
    let current = recipients(nil)
    #expect(current == ["Raixis", "the Ollama server at reported.example.test"])
    #expect(recipients("https://previous.example.test") == current)
    #expect(lookups == ["ollama", "ollama"])
    #expect(!Disclosure.Consent(accepted: ["Raixis"]).covers(current))
}
