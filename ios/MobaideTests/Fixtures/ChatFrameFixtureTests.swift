import XCTest
@testable import Mobaide

private struct ChatFramesFixtureFile: Decodable {
    let commands: [CommandCase]
    let server: [ServerCase]

    struct CommandCase: Decodable {
        let name: String
        let command: JSONValue
    }

    struct ServerCase: Decodable {
        let name: String
        let frame: JSONValue
    }
}

/// The iOS arm of `frames/chat_frames.json`: every golden command rebuilt
/// through the `ChatCommand` builders, and every golden agent frame decoded by
/// `ChatServerFrame.decode` and applied to a `ChatTimeline`, as the web and
/// Android clients do with the same file.
final class ChatFrameFixtureTests: XCTestCase {
    private let epoch = "9f3a1c2b7d4e"

    private func loadFile() throws -> ChatFramesFixtureFile {
        try FixtureLoader.load(ChatFramesFixtureFile.self, path: "frames/chat_frames.json")
    }

    private func builders() throws -> [String: (String) -> ChatCommand] {
        let fresh = ChatTimeline().syncRequest
        let resume = try loaded().syncRequest
        return [
            "sync_fresh": { .sync(id: $0, epoch: fresh.epoch, afterSeq: fresh.afterSeq) },
            "sync_resume": { .sync(id: $0, epoch: resume.epoch, afterSeq: resume.afterSeq) },
            "prompt_text": { .prompt(id: $0, text: "Fix the failing test", images: []) },
            "prompt_with_image": {
                .prompt(
                    id: $0,
                    text: "What is on this screen?",
                    images: [ChatImagePayload(mime: "image/png", data: "iVBORw0KGgo=")]
                )
            },
            "prompt_with_mentions": {
                .prompt(id: $0, text: "Explain @src/app.py and @docs/", images: [], mentions: ["src/app.py", "docs/"])
            },
            "cancel": { .cancel(id: $0) },
            "set_config_select": { .setConfig(id: $0, configId: "model", value: ChatConfigValue.string("sonnet").jsonValue) },
            "set_config_boolean": { .setConfig(id: $0, configId: "fast", value: ChatConfigValue.bool(true).jsonValue) },
            "respond_permission": { .respondPermission(id: $0, requestId: "r:9", optionId: "allow") },
            "respond_form_accept": {
                .respondForm(
                    id: $0,
                    requestId: "r:12",
                    action: "accept",
                    values: ["framework": .string("vue"), "extras": .array([.string("lint")]), "strict": .bool(false)]
                )
            },
            "respond_form_decline": { .respondForm(id: $0, requestId: "r:12", action: "decline", values: nil) },
            "dequeue": { .dequeue(id: $0, queueId: "q:14") },
            "restart": { .restart(id: $0) },
            "steer": { .steer(id: $0, queueId: "q:14") },
            "sign_in_start": { .signInStart(id: $0, method: "claude_ai") },
            "sign_in_submit": { .signInSubmit(id: $0, value: "ab12-cd34") },
            "sign_in_cancel": { .signInCancel(id: $0) },
            "new_conversation": { .newConversation(id: $0) },
            "cancel_subagent": { .cancelSubagent(id: $0, subagentId: "sess-7f2a-agent-1") },
            "fork_chat": { .fork(id: $0, itemId: nil) },
            "fork_at_answer": { .fork(id: $0, itemId: "m:4") },
        ]
    }

    private func server(_ name: String) throws -> ChatServerFrame {
        let entry = try XCTUnwrap(try loadFile().server.first { $0.name == name }, "no server case \(name)")
        let payload = try WireJSON.encoder().encode(entry.frame)
        return try XCTUnwrap(ChatServerFrame.decode(payload), "\(name) did not decode")
    }

    private func snapshot() throws -> ChatSnapshotFrame {
        guard case .snapshot(let snapshot) = try server("snapshot_full") else {
            throw FixtureLoaderError.caseNotFound("snapshot_full is not a snapshot")
        }
        return snapshot
    }

    private func batch() throws -> ChatEventsFrame {
        guard case .events(let events) = try server("events_batch") else {
            throw FixtureLoaderError.caseNotFound("events_batch is not an events frame")
        }
        return events
    }

    private func loaded() throws -> ChatTimeline {
        var timeline = ChatTimeline()
        _ = timeline.apply(.snapshot(try snapshot()))
        return timeline
    }

    private func itemKind(_ item: ChatItem) -> String {
        switch item.body {
        case .user: return "user"
        case .agent: return "agent"
        case .thought: return "thought"
        case .tool: return "tool"
        case .notice: return "notice"
        case .compaction: return "compaction"
        case .turnEnd: return "turn_end"
        case .error: return "error"
        case .subagent: return "subagent"
        }
    }

    private func requestKind(_ request: ChatPendingRequest) -> String {
        switch request {
        case .permission: return "permission"
        case .form: return "form"
        case .signIn: return "sign_in"
        case .other: return "other"
        }
    }

    func testEveryGoldenCommandHasABuilder() throws {
        let file = try loadFile()
        XCTAssertEqual(file.commands.map(\.name).sorted(), try builders().keys.sorted())
    }

    func testEveryGoldenCommandIsEncodedByTheBuilders() throws {
        let file = try loadFile()
        let builders = try builders()
        XCTAssertFalse(file.commands.isEmpty)
        for commandCase in file.commands {
            guard case .object(let fields) = commandCase.command, case .string(let id) = fields["id"] else {
                return XCTFail("\(commandCase.name): command has no id")
            }
            let build = try XCTUnwrap(builders[commandCase.name], "no builder for \(commandCase.name)")
            let bytes = build(id).encoded

            XCTAssertEqual(bytes.first, ChatFrameType.command, commandCase.name)
            let tree = try WireJSON.decoder().decode(JSONValue.self, from: Data(bytes.dropFirst()))
            XCTAssertEqual(tree, commandCase.command, commandCase.name)
        }
    }

    func testEveryServerFrameDecodes() throws {
        let file = try loadFile()
        XCTAssertFalse(file.server.isEmpty)
        for serverCase in file.server {
            let payload = try WireJSON.encoder().encode(serverCase.frame)
            XCTAssertNotNil(ChatServerFrame.decode(payload), serverCase.name)
        }
    }

    func testSnapshotDecodesItemsAndState() throws {
        let frame = try snapshot()

        XCTAssertEqual(frame.epoch, epoch)
        XCTAssertEqual(frame.seq, 41)
        XCTAssertFalse(frame.truncated)
        XCTAssertEqual(
            frame.items.map(itemKind),
            ["user", "thought", "agent", "tool", "tool", "notice", "compaction", "turn_end", "error"]
        )
        guard case .user(_, let attachments) = frame.items[0].body else { return XCTFail("not a user item") }
        XCTAssertEqual(attachments.map(\.kind), ["image"])
        guard case .tool(let edit) = frame.items[3].body else { return XCTFail("not a tool item") }
        XCTAssertEqual(edit.locations.map(\.label), ["/home/user/proj/login.py:12"])
        XCTAssertEqual(edit.content, [.diff(ChatDiff(
            path: "/home/user/proj/login.py",
            newFile: false,
            diff: "@@ -1,2 +1,2 @@\n-if user:\n+if user is not None:\n     login(user)",
            added: 1,
            removed: 1,
            truncated: false
        ))])
        XCTAssertEqual(frame.items[7].body, .turnEnd(stopReason: "cancelled", text: "Stopped"))

        let state = frame.state
        XCTAssertEqual(state.status, "running")
        XCTAssertEqual(state.agent?.title, "Claude Agent")
        XCTAssertEqual(state.config.map(\.id), ["mode", "model", "fast"])
        XCTAssertEqual(state.config.map(\.type), ["select", "select", "boolean"])
        XCTAssertEqual(state.config.map(\.value), [.string("default"), .string("opus"), .bool(false)])
        XCTAssertEqual(state.commands.map(\.name), ["review", "compact"])
        XCTAssertEqual(state.usage?.used, 53_000)
        XCTAssertEqual(state.usage?.size, 200_000)
        XCTAssertEqual(state.usage?.costAmount, 0.045)
        XCTAssertEqual(state.usage?.costCurrency, "USD")
        XCTAssertEqual(state.plan.map(\.status), ["completed", "in_progress", "pending"])
        XCTAssertEqual(state.requests.map(requestKind), ["permission", "form"])
        guard case .permission(let permission) = state.requests[0] else { return XCTFail("not a permission") }
        XCTAssertEqual(permission.toolCallId, "toolu_02")
        XCTAssertEqual(permission.options.map(\.id), ["allow", "always", "reject"])
        guard case .form(let form) = state.requests[1] else { return XCTFail("not a form") }
        XCTAssertNil(form.toolCallId)
        XCTAssertEqual(form.fields.map(\.type), ["select", "multiselect", "text", "boolean", "integer"])
        XCTAssertEqual(state.queue.map(\.id), ["q:14"])
        XCTAssertEqual(state.queue.map(\.text), ["Also update the README"])
        XCTAssertTrue(state.promptImages)
        XCTAssertTrue(state.promptMentions)
        XCTAssertTrue(state.steering)
        XCTAssertTrue(state.newConversation)
    }

    func testEventsBatchAppliesOnTopOfTheSnapshot() throws {
        var timeline = try loaded()
        let itemsInSnapshot = timeline.items.count

        let result = timeline.apply(.events(try batch()))

        XCTAssertNil(result.sync)
        XCTAssertEqual(result.changes, [.items, .state])
        XCTAssertEqual(timeline.seq, 45)
        XCTAssertEqual(timeline.items.count, itemsInSnapshot + 2)
        XCTAssertEqual(timeline.items.first { $0.id == "m:8" }?.body, .agent(text: "Done: the tests pass."))
        guard case .tool(let running) = timeline.items.last?.body else { return XCTFail("not a tool item") }
        XCTAssertEqual(running.status, "in_progress")
        XCTAssertEqual(timeline.state.status, "ready")
        XCTAssertNil(timeline.state.turnStartedAt)
        XCTAssertTrue(timeline.state.requests.isEmpty)
        XCTAssertEqual(timeline.state.queue.count, 1)

        let items = timeline.items
        let ack = timeline.apply(try server("events_empty_ack"))

        XCTAssertEqual(ack.changes, [])
        XCTAssertNil(ack.sync)
        XCTAssertEqual(timeline.items, items)
    }

    func testRemoveEventsDropTheItemIgnoreAnUnknownIdAndKeepLaterEventsOnTheRightItem() throws {
        var timeline = try loaded()
        _ = timeline.apply(.events(try batch()))
        let itemsBefore = timeline.items.count

        let result = timeline.apply(try server("events_remove"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(result.changes, [.items])
        XCTAssertEqual(timeline.seq, 48)
        XCTAssertEqual(timeline.items.count, itemsBefore - 1)
        XCTAssertFalse(timeline.items.contains { $0.id == "n:5" })
        XCTAssertEqual(timeline.items.first { $0.id == "m:8" }?.body, .agent(text: "Done: the tests pass. All green."))
    }

    func testSyncRulesOnTheGoldenFrames() throws {
        let events = try batch()
        XCTAssertEqual(try loaded().syncRequest, .resume(epoch: epoch, afterSeq: 41))

        var replayed = try loaded()
        _ = replayed.apply(.events(events))
        let again = replayed.apply(.events(events))
        XCTAssertEqual(again.changes, [])
        XCTAssertNil(again.sync)
        XCTAssertEqual(replayed.seq, 45)

        var gapped = try loaded()
        let gap = gapped.apply(.events(ChatEventsFrame(epoch: events.epoch, seq: events.seq, events: Array(events.events.dropFirst()))))
        XCTAssertEqual(gap.sync, .resume(epoch: epoch, afterSeq: 41))
        XCTAssertEqual(gapped.seq, 41)

        var otherEpoch = try loaded()
        let before = otherEpoch.items
        let other = otherEpoch.apply(.events(ChatEventsFrame(epoch: "other", seq: events.seq, events: events.events)))
        XCTAssertEqual(other.sync, .fresh)
        XCTAssertEqual(otherEpoch.items, before)
    }

    func testSignInEventsDecodeBothStages() throws {
        var timeline = try loaded()
        _ = timeline.apply(.events(try batch()))
        _ = timeline.apply(try server("events_remove"))
        guard case .events(let frame) = try server("events_sign_in") else {
            return XCTFail("events_sign_in is not an events frame")
        }

        let first = timeline.apply(.events(ChatEventsFrame(epoch: frame.epoch, seq: 49, events: Array(frame.events.prefix(1)))))

        XCTAssertNil(first.sync)
        XCTAssertEqual(timeline.state.requests.map(requestKind), ["sign_in"])
        guard case .signIn(let choose) = timeline.state.requests.first else { return XCTFail("not a sign-in") }
        XCTAssertEqual(choose.id, "sign-in")
        XCTAssertEqual(choose.title, "Sign in to Claude Code")
        XCTAssertEqual(choose.stage, "choose")
        XCTAssertFalse(choose.waiting)
        XCTAssertEqual(choose.methods, [
            .init(id: "claude_ai", name: "Claude subscription", description: "Pro, Max, Team or Enterprise plan"),
            .init(id: "console", name: "Anthropic Console", description: "API usage billing"),
        ])
        XCTAssertNil(choose.url)
        XCTAssertNil(choose.userCode)
        XCTAssertNil(choose.input)
        XCTAssertFalse(choose.busy)
        XCTAssertNil(choose.error)

        let second = timeline.apply(.events(frame))

        XCTAssertNil(second.sync)
        XCTAssertEqual(timeline.seq, 50)
        guard case .signIn(let waiting) = timeline.state.requests.first else { return XCTFail("not a sign-in") }
        XCTAssertEqual(waiting.title, "Sign in to Codex")
        XCTAssertTrue(waiting.waiting)
        XCTAssertEqual(waiting.methods.map(\.id), ["chatgpt", "api_key"])
        XCTAssertEqual(waiting.url, URL(string: "https://auth.openai.com/codex/device"))
        XCTAssertEqual(waiting.userCode, "CIQN-Y66ME")
        XCTAssertEqual(waiting.input, .init(label: "Code from the sign-in page", secret: false))
        XCTAssertTrue(waiting.busy)
        XCTAssertEqual(waiting.error, "That code did not work. Try again.")
    }

    func testBackgroundWorkStaysUntilAPatchClearsIt() throws {
        var timeline = try loaded()
        for name in ["events_batch", "events_remove", "events_sign_in"] {
            _ = timeline.apply(try server(name))
        }
        XCTAssertEqual(timeline.state.background, .working)

        let result = timeline.apply(try server("events_background_cleared"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 51)
        XCTAssertEqual(timeline.state.status, "running")
        XCTAssertNil(timeline.state.background)
    }

    func testLimitWaitStaysUntilAPatchClearsIt() throws {
        var timeline = try loaded()
        for name in ["events_batch", "events_remove", "events_sign_in", "events_background_cleared"] {
            _ = timeline.apply(try server(name))
        }

        let result = timeline.apply(try server("events_limit_wait"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 53)
        XCTAssertEqual(timeline.state.queue.map(\.id), ["q:20"])
        let wait = try XCTUnwrap(timeline.state.limitWait)
        XCTAssertEqual(wait.queueId, "q:20")
        XCTAssertEqual(wait.resetsAt, "2026-11-07T17:00:00+00:00")
        XCTAssertEqual(wait.continuesAt, "2026-11-07T17:01:00+00:00")
        XCTAssertEqual(wait.limitType, "five_hour")

        _ = timeline.apply(try server("events_limit_wait_cleared"))

        XCTAssertEqual(timeline.seq, 54)
        XCTAssertTrue(timeline.state.queue.isEmpty)
        XCTAssertNil(timeline.state.limitWait)
    }

    func testSubagentEventsAddACardItsToolCallAndANestedCardThenEndTheCard() throws {
        var timeline = try loaded()
        for name in [
            "events_batch", "events_remove", "events_sign_in", "events_background_cleared",
            "events_limit_wait", "events_limit_wait_cleared",
        ] {
            _ = timeline.apply(try server(name))
        }

        let running = timeline.apply(try server("events_subagent_running"))

        XCTAssertNil(running.sync)
        XCTAssertEqual(timeline.seq, 57)
        let cardItem = try XCTUnwrap(timeline.items.first { $0.id == "sa:sess-7f2a-agent-1" })
        guard case .subagent(let card) = cardItem.body else { return XCTFail("not a subagent item") }
        XCTAssertEqual(card.subagentId, "sess-7f2a-agent-1")
        XCTAssertNil(card.parentSubagentId)
        XCTAssertEqual(card.title, "Find the login code")
        XCTAssertEqual(card.description, "Explore")
        XCTAssertEqual(card.task, "Find where the login handler checks the user.")
        XCTAssertEqual(card.state, "running")
        XCTAssertNil(card.stopReason)
        XCTAssertNil(card.result)
        XCTAssertTrue(card.canCancel)
        XCTAssertEqual(card.plan.map(\.content), ["Find the handler", "Check the user test"])
        XCTAssertEqual(card.plan.map(\.status), ["completed", "in_progress"])
        let toolItem = try XCTUnwrap(timeline.items.first { $0.id == "sess-7f2a-agent-1:toolu_07" })
        guard case .tool(let tool) = toolItem.body else { return XCTFail("not a tool item") }
        XCTAssertEqual(tool.subagentId, "sess-7f2a-agent-1")
        let nestedItem = try XCTUnwrap(timeline.items.first { $0.id == "sa:sess-7f2a-agent-2" })
        guard case .subagent(let nested) = nestedItem.body else { return XCTFail("not a subagent item") }
        XCTAssertEqual(nested.parentSubagentId, "sess-7f2a-agent-1")
        XCTAssertEqual(nested.state, "requires_action")
        XCTAssertFalse(nested.canCancel)
        let itemCount = timeline.items.count

        _ = timeline.apply(try server("events_subagent_done"))

        XCTAssertEqual(timeline.seq, 58)
        XCTAssertEqual(timeline.items.count, itemCount)
        let doneItem = try XCTUnwrap(timeline.items.first { $0.id == "sa:sess-7f2a-agent-1" })
        guard case .subagent(let done) = doneItem.body else { return XCTFail("not a subagent item") }
        XCTAssertEqual(done.state, "idle")
        XCTAssertEqual(done.stopReason, "end_turn")
        XCTAssertEqual(done.result, "The login handler checks the user in login.py, line 12.")
        XCTAssertFalse(done.canCancel)
        XCTAssertTrue(done.plan.isEmpty)
    }

    func testPromptSuggestionsDecodeAndTheTurnStartWithdrawsThem() throws {
        var timeline = try loaded()
        for name in [
            "events_batch", "events_remove", "events_sign_in", "events_background_cleared",
            "events_limit_wait", "events_limit_wait_cleared", "events_subagent_running", "events_subagent_done",
        ] {
            _ = timeline.apply(try server(name))
        }
        let frame = try server("events_prompt_suggestions")
        guard case .events(let events) = frame, case .state(_, let offered) = events.events.first else {
            return XCTFail("events_prompt_suggestions does not start with a state patch")
        }
        XCTAssertEqual(offered.promptSuggestions, ["Run the tests and fix what breaks"])

        let result = timeline.apply(frame)

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 60)
        XCTAssertEqual(timeline.state.status, "running")
        XCTAssertEqual(timeline.state.promptSuggestions, [])
    }

    func testForkEventsOfferTheForksAndMarkTheAnswerAndTheResultNamesTheNewSession() throws {
        var timeline = try loaded()
        // The snapshot is from an agent without fork: it offers none.
        XCTAssertEqual(timeline.state.fork, ChatForkSupport())
        XCTAssertEqual(timeline.items.first { $0.id == "m:3" }?.forkPoint, false)
        for name in [
            "events_batch", "events_remove", "events_sign_in", "events_background_cleared",
            "events_limit_wait", "events_limit_wait_cleared", "events_subagent_running", "events_subagent_done",
            "events_prompt_suggestions",
        ] {
            _ = timeline.apply(try server(name))
        }

        let result = timeline.apply(try server("events_fork"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 62)
        XCTAssertTrue(timeline.state.fork.chat)
        XCTAssertTrue(timeline.state.fork.atAnswer)
        let answer = try XCTUnwrap(timeline.items.first { $0.id == "m:4" })
        XCTAssertEqual(answer.body, .agent(text: "Fixed: the token is now checked before the redirect."))
        XCTAssertTrue(answer.forkPoint)

        guard case .result(let frame) = try server("result_fork") else { return XCTFail("result_fork is not a result") }
        let forked = try XCTUnwrap(ChatForkResult(data: frame.data))
        XCTAssertEqual(forked.sessionId, "5e0c7a9b21f4")
        XCTAssertEqual(forked.session?.session_id, "5e0c7a9b21f4")
        XCTAssertEqual(forked.session?.isChat, true)
        // A row of another session is not the new one's: the client opens the id alone.
        guard case .object(var fields)? = frame.data, case .object(var row)? = fields["session"] else {
            return XCTFail("result_fork has no session row")
        }
        row["session_id"] = .string("other")
        fields["session"] = .object(row)
        let other = try XCTUnwrap(ChatForkResult(data: .object(fields)))
        XCTAssertEqual(other.sessionId, "5e0c7a9b21f4")
        XCTAssertNil(other.session)
        fields["session_id"] = nil
        XCTAssertNil(ChatForkResult(data: .object(fields)))
    }

    func testRetryStaysUntilAPatchClearsIt() throws {
        var timeline = try loaded()
        for name in [
            "events_batch", "events_remove", "events_sign_in", "events_background_cleared",
            "events_limit_wait", "events_limit_wait_cleared", "events_subagent_running", "events_subagent_done",
            "events_prompt_suggestions", "events_fork",
        ] {
            _ = timeline.apply(try server(name))
        }

        let result = timeline.apply(try server("events_retry"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 63)
        XCTAssertEqual(
            timeline.state.retry,
            ChatRetry(attempt: 2, retryAt: "2026-11-07T17:05:00+00:00", reason: "rate_limit", message: "Rate limit exceeded")
        )

        _ = timeline.apply(try server("events_retry_cleared"))

        XCTAssertEqual(timeline.seq, 64)
        XCTAssertNil(timeline.state.retry)
    }

    func testPlanUsageStaysUntilAPatchClearsIt() throws {
        var timeline = try loaded()
        for name in [
            "events_batch", "events_remove", "events_sign_in", "events_background_cleared",
            "events_limit_wait", "events_limit_wait_cleared", "events_subagent_running", "events_subagent_done",
            "events_prompt_suggestions", "events_fork", "events_retry", "events_retry_cleared",
        ] {
            _ = timeline.apply(try server(name))
        }
        XCTAssertEqual(timeline.state.planUsage, [])

        let result = timeline.apply(try server("events_plan_usage"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 65)
        XCTAssertEqual(
            timeline.state.planUsage,
            [
                ChatPlanMeter(
                    label: "5-hour limit", percent: 91, windowMinutes: 300, level: .warning,
                    resetsAt: "2026-11-07T17:00:00+00:00"
                ),
                ChatPlanMeter(
                    label: "Weekly limit", percent: 64, windowMinutes: 10080, level: .ok,
                    resetsAt: "2026-11-10T09:00:00+00:00"
                ),
                ChatPlanMeter(label: "Opus weekly", percent: 0, windowMinutes: 10080, level: .ok, resetsAt: nil),
            ]
        )

        _ = timeline.apply(try server("events_plan_usage_cleared"))

        XCTAssertEqual(timeline.seq, 66)
        XCTAssertEqual(timeline.state.planUsage, [])
    }

    func testCardEventsDrawTheGoldenCardIgnoreUnknownKeysAndKeepTheTextVersionOfARefusedCall() throws {
        var timeline = try loaded()
        for name in [
            "events_batch", "events_remove", "events_sign_in", "events_background_cleared",
            "events_limit_wait", "events_limit_wait_cleared", "events_subagent_running", "events_subagent_done",
            "events_prompt_suggestions", "events_fork", "events_retry", "events_retry_cleared",
        ] {
            _ = timeline.apply(try server(name))
        }

        let result = timeline.apply(try server("events_card"))

        XCTAssertNil(result.sync)
        XCTAssertEqual(timeline.seq, 66)
        let item = try XCTUnwrap(timeline.items.first { $0.id == "toolu_c1" })
        guard case .tool(let call) = item.body else { return XCTFail("not a tool item") }
        let card = try XCTUnwrap(call.card, "the golden card is drawn")
        XCTAssertEqual(card.title, "Release check")
        XCTAssertEqual(card.root.children.map(\.id), ["head", "summary", "stats", "box", "rule", "fails", "next", "notify", "note", "go"])
        XCTAssertEqual(card.blocks.count, 18, "the first 14 blocks of the catalog are drawn")
        XCTAssertEqual(card.blocks["passed"]?.kind, .stat(text: "128", label: "Passed", tone: .ok))
        XCTAssertEqual(card.blocks["docs_icon"]?.accessibility, ChatCardAccessibility(label: "Warning", description: nil))
        XCTAssertEqual(card.startValue("next"), .choices(["fix"]))
        XCTAssertEqual(card.startValue("note"), .text(""))
        XCTAssertEqual(
            call.cardText,
            "Release check: 128 tests passed, 2 failed (test_login on Windows, test_upload).\nThe docs are out of date.\nNext step: fix the failures or ship anyway."
        )

        _ = timeline.apply(try server("events_card_unknown_fields"))

        XCTAssertEqual(timeline.seq, 67)
        let planet = try XCTUnwrap(timeline.items.first { $0.id == "toolu_c4" }?.card, "unknown keys are ignored")
        XCTAssertEqual(planet.blocks["moons"]?.accessibility, ChatCardAccessibility(label: "Show the moons", description: nil))
        XCTAssertEqual(planet.actionMessage(buttonId: "pick", values: [:]), "Pick\nPlanet: None\nShow moons: Yes")

        _ = timeline.apply(try server("events_card_failed"))

        XCTAssertEqual(timeline.seq, 68)
        let refused = try XCTUnwrap(timeline.items.first { $0.id == "toolu_c2" })
        guard case .tool(let refusedCall) = refused.body else { return XCTFail("not a tool item") }
        XCTAssertNil(refusedCall.card)
        XCTAssertEqual(refusedCall.status, "failed")
        XCTAssertEqual(refusedCall.cardText, "A map of the office.")

        _ = timeline.apply(try server("events_card_more_blocks"))

        XCTAssertEqual(timeline.seq, 69)
        let plan = try XCTUnwrap(timeline.items.first { $0.id == "toolu_c5" }?.card, "the card with the newer blocks is drawn")
        XCTAssertEqual(plan.blocks.count, 16)
        XCTAssertEqual(plan.blocks["ready"]?.kind, .progress(label: "Checks done", percent: 75, tone: .ok))
        XCTAssertEqual(plan.blocks["go"]?.kind, .button(label: "Start the rollout", primary: true))
        XCTAssertEqual(plan.blocks["budget"]?.kind, .textField(ChatCardTextInput(
            label: "Budget in $", variant: .number, placeholder: "For example 250", path: "budget"
        )))
        XCTAssertEqual(plan.inputs.map(\.start), [
            .number(25), .text("2027-01-15T09:30"), .choices(["frankfurt", "us_east"]), .text(""),
            .text("Watch the error rate.\nStop at 1%."),
        ])
    }

    func testAReplayedSnapshotDrawsTheCardOfItsHistory() throws {
        guard case .snapshot(let frame) = try server("snapshot_card_replayed") else {
            return XCTFail("snapshot_card_replayed is not a snapshot")
        }
        var timeline = ChatTimeline()

        _ = timeline.apply(.snapshot(frame))

        XCTAssertEqual(timeline.items.map(\.id), ["u:1", "toolu_c3", "m:2"])
        let card = try XCTUnwrap(timeline.items[1].card)
        XCTAssertEqual(card.title, "Pick a planet")
        XCTAssertEqual(card.actionMessage(buttonId: "pick", values: [:]), "Pick\nPlanet: None\nShow moons: No")
    }

    func testResultsDecode() throws {
        guard case .result(let ok) = try server("result_ok") else { return XCTFail("result_ok is not a result") }
        XCTAssertEqual(ok, ChatResultFrame(
            id: "c-3",
            ok: true,
            data: .object(["queued": .bool(true), "queue_id": .string("q:14")]),
            error: nil
        ))

        guard case .result(let refused) = try server("result_error") else { return XCTFail("result_error is not a result") }
        XCTAssertEqual(refused, ChatResultFrame(id: "c-8", ok: false, data: nil, error: "This request was already answered"))
    }
}
