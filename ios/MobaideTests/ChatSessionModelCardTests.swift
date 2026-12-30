import XCTest
@testable import Mobaide

/// Taps on a rich-answer card in `ChatSessionModel`: a tap sends one normal
/// `prompt` with the card's action message and turns the card off in this
/// app; a refused or lost tap, or a queued tap the user removes, turns it on
/// again.
@MainActor
final class ChatSessionModelCardTests: XCTestCase {
    private struct Live {
        let model: ChatSessionModel
        let connection: FakeWebSocketConnection
    }

    private static let itemId = "toolu_c3"

    private static let cardItem = [
        #"{"id":"toolu_c3","type":"tool","title":"Pick a planet","kind":"other","#,
        #""status":"completed","subtitle":null,"locations":[],"input":null,"#,
        #""content":[{"type":"text","text":"Pick a planet: Mercury, Venus or Mars."}],"#,
        #""card":{"version":"1.0","catalogId":"mobaide.com:cards.v1","title":"Pick a planet","components":["#,
        #"{"id":"root","component":"Column","children":["planet","moons","pick"]},"#,
        #"{"id":"planet","component":"ChoicePicker","label":"Planet","variant":"mutuallyExclusive","options":["#,
        #"{"label":"Mercury","value":"mercury"},{"label":"Venus","value":"venus"},{"label":"Mars","value":"mars"}],"#,
        #""value":{"@path":"/planet"}},"#,
        #"{"id":"moons","component":"CheckBox","label":"Show moons","value":{"@path":"/moons"}},"#,
        #"{"id":"pick","component":"Button","label":"Pick"}],"dataModel":{}}}"#,
    ].joined()

    private func snapshot(epoch: String, state: String) -> String {
        #"{"t":"snapshot","epoch":"\#(epoch)","seq":1,"truncated":false,"state":{\#(state)},"items":[\#(Self.cardItem)]}"#
    }

    /// A model on a live socket whose snapshot holds the card and the state `state` (without braces).
    private func liveModel(state: String) async throws -> Live {
        let factory = FakeWebSocketTransportFactory()
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let tracker = ForegroundSessionTracker()
        let model = ChatSessionModel(
            sessionId: "chat-1",
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore,
            foregroundSessionTracker: tracker,
            reviewPrompt: TerminalTestSupport.reviewPrompt(
                preferencesStore: TerminalTestSupport.isolatedPreferencesStore(),
                foregroundSessionTracker: tracker
            )
        )
        model.markVisible()
        let connection = try await factory.connection(1)
        connection.emit(.opened)
        emit(connection, snapshot(epoch: "e1", state: state))
        await waitUntil { model.isLive && model.items.contains { $0.id == Self.itemId } }
        return Live(model: model, connection: connection)
    }

    private func emit(_ connection: FakeWebSocketConnection, _ frame: String) {
        connection.emit(.binary(Data([ChatFrameType.agent]) + Data(frame.utf8)))
    }

    /// The commands with `op` sent so far.
    private func sent(_ op: String, _ connection: FakeWebSocketConnection) throws -> [[String: JSONValue]] {
        try connection.sentBinaries
            .filter { $0.first == ChatFrameType.command }
            .map { try WireJSON.decoder().decode(JSONValue.self, from: Data($0.dropFirst())) }
            .compactMap { value -> [String: JSONValue]? in
                guard case .object(let fields) = value, fields["op"] == .string(op) else { return nil }
                return fields
            }
    }

    /// Waits until `number` `op` commands were sent, then answers the last one.
    private func answer(_ op: String, number: Int, _ live: Live, ok: Bool = true, rest: String = "") async throws {
        await waitUntil { ((try? self.sent(op, live.connection).count) ?? 0) >= number }
        let commands = try sent(op, live.connection)
        guard commands.count == number, case .string(let id)? = commands[number - 1]["id"] else {
            return XCTFail("\(commands.count) \(op) commands were sent, not \(number)")
        }
        emit(live.connection, #"{"t":"result","id":"\#(id)","ok":\#(ok)\#(rest)}"#)
    }

    private func drawnCard(_ model: ChatSessionModel) throws -> ChatCard {
        try XCTUnwrap(model.items.first { $0.id == Self.itemId }?.card)
    }

    func testATapSendsTheCardsMessageOnceAndARefusedTapTurnsTheCardOnAgain() async throws {
        let live = try await liveModel(state: #""status":"ready""#)
        defer { live.model.disconnect() }
        let card = try drawnCard(live.model)
        let cardState = live.model.cardState(Self.itemId)
        cardState.values["planet"] = .choices(["mars"])
        cardState.values["moons"] = .flag(true)

        live.model.sendCardAction(card, itemId: Self.itemId, buttonId: "pick")
        live.model.sendCardAction(card, itemId: Self.itemId, buttonId: "pick")

        XCTAssertTrue(cardState.sent)
        await waitUntil { (try? self.sent("prompt", live.connection).count) == 1 }
        let prompt = try XCTUnwrap(sent("prompt", live.connection).first)
        XCTAssertEqual(prompt["text"], .string("Pick\nPlanet: Mars\nShow moons: Yes"))
        try await answer("prompt", number: 1, live, ok: false, rest: #","error":"The agent is busy""#)
        await waitUntil { !cardState.sent }

        XCTAssertFalse(cardState.sent)
        XCTAssertEqual(live.model.message?.text, "The agent is busy")
        XCTAssertEqual(live.model.message?.tone, .danger)
        XCTAssertEqual(try sent("prompt", live.connection).count, 1, "the second tap sent nothing")
        XCTAssertEqual(live.model.cardState(Self.itemId).values["planet"], .choices(["mars"]), "the inputs stay as the user left them")
    }

    func testAQueuedTapTurnsTheCardOnAgainWhenItsMessageIsRemovedButNotAfterTheAgentRestarted() async throws {
        let live = try await liveModel(state: #""status":"running""#)
        defer { live.model.disconnect() }
        let card = try drawnCard(live.model)
        let cardState = live.model.cardState(Self.itemId)

        live.model.sendCardAction(card, itemId: Self.itemId, buttonId: "pick")
        try await answer("prompt", number: 1, live, rest: #","data":{"queued":true,"queue_id":"q:3"}"#)
        await waitUntil { cardState.queueId == "q:3" }
        XCTAssertTrue(cardState.sent)
        emit(live.connection, #"{"t":"events","epoch":"e1","seq":2,"events":[{"type":"state","seq":2,"#
            + #""patch":{"queue":[{"id":"q:3","text":"Pick","images":0}]}}]}"#)
        await waitUntil { live.model.state.queue.map(\.id) == ["q:3"] }

        live.model.dequeue(live.model.state.queue[0])
        try await answer("dequeue", number: 1, live)
        await waitUntil { !cardState.sent }

        XCTAssertFalse(cardState.sent)
        XCTAssertNil(cardState.queueId)

        live.model.sendCardAction(card, itemId: Self.itemId, buttonId: "pick")
        try await answer("prompt", number: 2, live, rest: #","data":{"queued":true,"queue_id":"q:1"}"#)
        await waitUntil { cardState.queueId == "q:1" }
        // A restarted agent counts its queue ids from q:1 again: this q:1 is another message.
        emit(live.connection, snapshot(epoch: "e2", state: #""status":"running","queue":[{"id":"q:1","text":"Other","images":0}]"#))
        await waitUntil { cardState.queueId == nil }
        live.model.dequeue(live.model.state.queue[0])
        try await answer("dequeue", number: 2, live)
        emit(live.connection, #"{"t":"events","epoch":"e2","seq":2,"events":[{"type":"state","seq":2,"patch":{"queue":[]}}]}"#)
        await waitUntil { live.model.state.queue.isEmpty }

        XCTAssertTrue(cardState.sent, "removing another message keeps the card off")
    }

    func testALostTapTurnsTheCardOnAgainAndAChatThatCannotReachTheAgentTakesNoTap() async throws {
        let live = try await liveModel(state: #""status":"ready""#)
        defer { live.model.disconnect() }
        let card = try drawnCard(live.model)
        let cardState = live.model.cardState(Self.itemId)

        live.model.sendCardAction(card, itemId: Self.itemId, buttonId: "pick")
        await waitUntil { (try? self.sent("prompt", live.connection).count) == 1 }
        live.connection.emit(.closed(code: 1006, reason: ""))
        await waitUntil { !cardState.sent }

        XCTAssertFalse(cardState.sent)
        XCTAssertEqual(live.model.message?.text, ChatSessionModel.connectionDroppedNotice)
        XCTAssertFalse(live.model.isLive)

        live.model.sendCardAction(card, itemId: Self.itemId, buttonId: "pick")

        XCTAssertFalse(cardState.sent)
    }
}
