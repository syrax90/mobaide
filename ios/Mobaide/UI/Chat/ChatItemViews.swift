import SwiftUI
import UIKit

/// One timeline row. Equatable on its inputs so a streaming batch re-renders
/// only the rows whose item changed.
struct ChatItemRow: View, Equatable {
    let item: ChatItem
    /// The newest item while a turn runs: it gets the streaming affordances.
    let streaming: Bool
    let expanded: Bool
    let waitingForApproval: Bool
    let canRestart: Bool
    /// An answer the chat can fork at: shows **Fork from here** under it.
    var forkable = false
    var forkEnabled = true
    var forkingHere = false
    /// The view state of the item's card; nil for an item with no card.
    var cardState: ChatCardState? = nil
    /// The chat can send a card's tap now.
    var cardsEnabled = false
    let onToggle: () -> Void
    let onRestart: () -> Void
    var onFork: () -> Void = {}
    var onCardPress: (ChatCard, String) -> Void = { _, _ in }

    nonisolated static func == (lhs: ChatItemRow, rhs: ChatItemRow) -> Bool {
        lhs.item == rhs.item && lhs.streaming == rhs.streaming && lhs.expanded == rhs.expanded
            && lhs.waitingForApproval == rhs.waitingForApproval && lhs.canRestart == rhs.canRestart
            && lhs.forkable == rhs.forkable && lhs.forkEnabled == rhs.forkEnabled
            && lhs.forkingHere == rhs.forkingHere && lhs.cardState === rhs.cardState
            && lhs.cardsEnabled == rhs.cardsEnabled
    }

    var body: some View {
        switch item.body {
        case .user(let text, let attachments):
            ChatUserBubble(text: text, attachments: attachments)
        case .agent(let text):
            ChatAgentText(
                id: item.id,
                text: text,
                streaming: streaming,
                onFork: forkable ? onFork : nil,
                forkEnabled: forkEnabled,
                forking: forkingHere
            )
        case .thought(let text):
            ChatThoughtRow(id: item.id, text: text, streaming: streaming, expanded: expanded, onToggle: onToggle)
        case .tool(let tool):
            if let card = tool.card, let cardState {
                ChatCardView(
                    itemId: item.id,
                    card: card,
                    text: tool.cardText,
                    state: cardState,
                    enabled: cardsEnabled,
                    onPress: { onCardPress(card, $0) }
                )
            } else {
                ChatToolRow(
                    id: item.id,
                    tool: tool,
                    expanded: expanded,
                    waitingForApproval: waitingForApproval,
                    onToggle: onToggle
                )
            }
        case .notice(let severity, let title, let text):
            ChatNoticeRow(severity: severity, title: title, text: text)
        case .compaction(let status, let text):
            ChatCompactionRow(id: item.id, status: status, text: text, expanded: expanded, onToggle: onToggle)
        case .turnEnd(_, let text):
            ChatTurnEndRow(text: text)
        case .error(let text):
            ChatErrorRow(text: text, canRestart: canRestart, onRestart: onRestart)
        case .subagent:
            // ChatTimelineView shows a subagent as a ChatSubagentCard, which needs its children.
            EmptyView()
        }
    }
}

/// Focus view: one folded run of thinking and tool calls; opens in place.
struct ChatStepsRow: View {
    let count: Int
    let live: Bool
    let current: String?
    let open: Bool
    let onToggle: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Button(action: onToggle) {
            HStack(spacing: 8) {
                Group {
                    if live {
                        PixelLoadingBlock(width: 7, height: 12)
                    } else {
                        Image(systemName: "list.bullet")
                            .foregroundStyle(colors.textMuted)
                    }
                }
                .frame(width: 20)
                label
                    .font(.subheadline)
                    .lineLimit(1)
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(colors.gray)
                    .rotationEffect(.degrees(open ? 90 : 0))
                Spacer(minLength: 0)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(open ? "Hide the steps" : "Show the steps")
        .accessibilityIdentifier("chat-steps-row")
    }

    private var label: Text {
        let steps = Text(ChatFocusView.stepsLabel(count)).foregroundStyle(colors.textMuted)
        guard live, let current else { return steps }
        return Text("\(Text(current).foregroundStyle(colors.text))\(Text(" · ").foregroundStyle(colors.textMuted))\(steps)")
    }
}

private struct ChatTurnEndRow: View {
    let text: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(colors.textMuted)
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
            .padding(.vertical, 2)
    }
}

struct ChatUserBubble: View {
    let text: String
    let attachments: [ChatAttachment]

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack {
            Spacer(minLength: 48)
            VStack(alignment: .trailing, spacing: 6) {
                if !text.isEmpty {
                    SelectableText(text, color: colors.text)
                }
                if !attachments.isEmpty {
                    // Wraps: a message can carry up to ten file chips named by their paths.
                    ChipFlowLayout(horizontalSpacing: 6, verticalSpacing: 6) {
                        ForEach(Array(attachments.enumerated()), id: \.offset) { _, attachment in
                            Label(
                                attachment.kind == "image" ? "Image" : (attachment.name ?? "File"),
                                systemImage: attachment.kind == "image" ? "photo" : "doc"
                            )
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .font(.caption)
                            .foregroundStyle(colors.textMuted)
                            .padding(EdgeInsets(top: 3, leading: 8, bottom: 3, trailing: 8))
                            .background(colors.bg2)
                            .pixelRing(colors.rule)
                        }
                    }
                }
            }
            .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
            .background(colors.surface2)
            .pixelRing(MobaideColorScheme.brand2)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel(accessibilityText)
    }

    /// The explicit label replaces the combined one, so it names the chips too.
    private var accessibilityText: String {
        let chips = attachments.map { $0.kind == "image" ? "Image" : ($0.name ?? "File") }
        let attached = "attached: " + chips.joined(separator: ", ")
        if chips.isEmpty { return "You: \(text)" }
        return text.isEmpty ? "You: \(attached)" : "You: \(text), \(attached)"
    }
}

struct ChatAgentText: View {
    let id: String
    let text: String
    let streaming: Bool
    var onFork: (() -> Void)?
    var forkEnabled = true
    var forking = false

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !text.isEmpty {
                ChatMarkdownView(text: text, cacheKey: id)
            }
            if streaming {
                PixelLoadingBlock(width: 8, height: 14)
                    .accessibilityLabel("Writing")
            }
            if let onFork {
                // A button, not a context menu: a long press selects the text.
                Button(action: onFork) {
                    Label(forking ? "Forking…" : "Fork from here", systemImage: "arrow.triangle.branch")
                        .font(.footnote)
                        .foregroundStyle(forkEnabled ? colors.textMuted : colors.gray)
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!forkEnabled)
                .accessibilityIdentifier("chat-fork-button")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct ChatThoughtRow: View {
    let id: String
    let text: String
    let streaming: Bool
    let expanded: Bool
    let onToggle: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button(action: onToggle) {
                HStack(spacing: 8) {
                    Image(systemName: "brain")
                        .foregroundStyle(streaming ? colors.accent : colors.textMuted)
                        .symbolEffect(.pulse, isActive: streaming)
                    Text(streaming ? "Thinking…" : "Thinking")
                        .font(.subheadline)
                        .foregroundStyle(colors.textMuted)
                    Image(systemName: "chevron.right")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(colors.gray)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                    Spacer(minLength: 0)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(streaming ? "Thinking" : "Thought")
            .accessibilityHint(expanded ? "Collapse" : "Expand")
            if expanded, !text.isEmpty {
                ChatMarkdownView(text: text, cacheKey: id, muted: true, textStyle: .callout)
                    .padding(.leading, 12)
                    .overlay(alignment: .leading) {
                        Rectangle().fill(colors.rule).frame(width: 2)
                    }
            }
        }
    }
}

enum ChatToolStyle {
    static func icon(_ kind: String) -> String {
        switch kind {
        case "read": return "eye"
        case "edit": return "pencil"
        case "delete": return "trash"
        case "move": return "arrow.right"
        case "search": return "magnifyingglass"
        case "execute": return "terminal"
        case "think": return "brain"
        case "fetch": return "globe"
        case "switch_mode": return "flag"
        default: return "wrench"
        }
    }
}

/// The tool call's status mark: hollow, working, done, failed, cancelled.
struct ChatToolStatusIcon: View {
    let status: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        Group {
            switch status {
            case "in_progress":
                PixelLoadingBlock(width: 7, height: 12)
            case "completed":
                Image(systemName: "checkmark").foregroundStyle(colors.ok)
            case "failed":
                Image(systemName: "xmark").foregroundStyle(colors.danger)
            case "cancelled":
                Image(systemName: "circle.slash").foregroundStyle(colors.gray)
            default:
                Image(systemName: "circle").foregroundStyle(colors.gray)
            }
        }
        .font(.footnote.weight(.semibold))
        .frame(width: 18)
        .accessibilityLabel(Self.label(status))
    }

    static func label(_ status: String) -> String {
        switch status {
        case "in_progress": return "Running"
        case "completed": return "Done"
        case "failed": return "Failed"
        case "cancelled": return "Cancelled"
        default: return "Pending"
        }
    }
}

struct ChatToolRow: View {
    let id: String
    let tool: ChatToolCall
    let expanded: Bool
    let waitingForApproval: Bool
    let onToggle: () -> Void

    @Environment(\.mobaideColors) private var colors
    @State private var inputShown = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button(action: onToggle) {
                header
            }
            .buttonStyle(.plain)
            .accessibilityHint(expanded ? "Collapse" : "Expand")
            if expanded {
                PixelDivider()
                details
                    .padding(EdgeInsets(top: 10, leading: 12, bottom: 12, trailing: 12))
            }
        }
        .background(colors.bg2)
        .pixelRing(waitingForApproval ? MobaideColorScheme.brand2 : colors.surface2)
    }

    private var header: some View {
        HStack(alignment: .center, spacing: 10) {
            Image(systemName: ChatToolStyle.icon(tool.kind))
                .font(.subheadline)
                .foregroundStyle(colors.textMuted)
                .frame(width: 20)
            VStack(alignment: .leading, spacing: 2) {
                Text(tool.title.isEmpty ? "Tool call" : tool.title)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(colors.text)
                    .lineLimit(1)
                if let subtitle = tool.subtitle, !subtitle.isEmpty, subtitle != tool.title {
                    Text(subtitle)
                        .font(.caption.monospaced())
                        .foregroundStyle(colors.textMuted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                if tool.status == "failed", let line = tool.firstTextLine, !line.isEmpty {
                    Text(line)
                        .font(.caption)
                        .foregroundStyle(colors.danger)
                        .lineLimit(2)
                }
                if waitingForApproval {
                    Text("Waiting for approval")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(colors.accent)
                }
            }
            Spacer(minLength: 4)
            if let stats = tool.diffStats {
                ChatDiffStat(added: stats.added, removed: stats.removed)
            }
            ChatToolStatusIcon(status: tool.status)
        }
        .padding(EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 12))
        .frame(minHeight: 46)
        .contentShape(Rectangle())
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(tool.content.enumerated()), id: \.offset) { index, part in
                ChatContentPartView(part: part, cacheKey: "\(id)#\(index)")
            }
            if !tool.locations.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(tool.locations.enumerated()), id: \.offset) { _, location in
                        ChatCopyableLine(text: location.label)
                    }
                }
            }
            if let input = tool.input, !input.isEmpty {
                Button {
                    inputShown.toggle()
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "chevron.right")
                            .font(.caption2.weight(.semibold))
                            .rotationEffect(.degrees(inputShown ? 90 : 0))
                        Text("Input")
                            .font(.caption)
                    }
                    .foregroundStyle(colors.textMuted)
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                if inputShown {
                    ScrollView(.horizontal, showsIndicators: false) {
                        SelectableText(input, style: .caption1, monospaced: true, color: colors.text, wraps: false)
                            .padding(8)
                    }
                    .background(colors.surface)
                    .pixelRing(colors.surface2)
                }
            }
            if tool.content.isEmpty, tool.locations.isEmpty, tool.input?.isEmpty != false {
                Text("No details")
                    .font(.caption)
                    .foregroundStyle(colors.textMuted)
            }
        }
    }
}

/// A subagent's card. Collapsed: its head and one line of progress or result.
/// Open: also its task, checklist, tool calls, nested cards, result and Stop.
/// A card that needs the user is always open. The card's own toggle and its
/// section toggles are kept in the model's expanded set as
/// `<item id>#<section>`, so a card scrolled out comes back the same.
struct ChatSubagentCard: View, Equatable {
    let node: ChatSubagentNode
    let nested: Bool
    let expandedItems: Set<String>
    let waitingToolIds: Set<String>
    let stopping: Set<String>
    let canStop: Bool
    let onToggle: (String) -> Void
    let onStop: (String) -> Void

    nonisolated static func == (lhs: ChatSubagentCard, rhs: ChatSubagentCard) -> Bool {
        lhs.node == rhs.node && lhs.nested == rhs.nested && lhs.expandedItems == rhs.expandedItems
            && lhs.waitingToolIds == rhs.waitingToolIds && lhs.stopping == rhs.stopping && lhs.canStop == rhs.canStop
    }

    @Environment(\.mobaideColors) private var colors

    private var subagent: ChatSubagent { node.subagent }

    private func key(_ section: String) -> String { "\(node.item.id)#\(section)" }

    private func isOpen(_ section: String) -> Bool { expandedItems.contains(key(section)) }

    private var needsYou: Bool { ChatFocusView.needsYou(node, waitingToolIds: waitingToolIds) }

    var body: some View {
        let open = needsYou || isOpen("card")
        VStack(alignment: .leading, spacing: 8) {
            if needsYou {
                header(chevron: nil)
            } else {
                Button { onToggle(key("card")) } label: {
                    header(chevron: open)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint(open ? "Collapse" : "Expand")
            }
            if open {
                details
            }
        }
        .padding(nested
            ? EdgeInsets(top: 8, leading: 10, bottom: 8, trailing: 10)
            : EdgeInsets(top: 10, leading: 12, bottom: 12, trailing: 12))
        .background(nested ? colors.surface : colors.bg2)
        .pixelRing(subagent.state == "requires_action" ? MobaideColorScheme.brand2 : colors.surface2)
        .padding(.leading, nested ? 8 : 0)
    }

    /// A collapsed card's one line: the newest tool call while it runs, else the start of its result.
    private var summary: Text? {
        let count = node.tools.count
        let counted = Text(count == 1 ? "1 tool call" : "\(count) tool calls").foregroundStyle(colors.textMuted)
        if subagent.isRunning, let newest = node.tools.last, case .tool(let call) = newest.body {
            let title = strippedTitle(call.title)
            return Text("\(counted)\(Text(" · ").foregroundStyle(colors.textMuted))\(Text(title.isEmpty ? "Tool call" : title).foregroundStyle(colors.text))")
        }
        if let preview = ChatFocusView.resultPreview(subagent.result) {
            return Text(preview).foregroundStyle(colors.textMuted)
        }
        return count > 0 ? counted : nil
    }

    @ViewBuilder
    private var details: some View {
        if let task = subagent.task, !task.isEmpty {
            ChatSubagentTask(text: task, open: isOpen("task")) { onToggle(key("task")) }
        }
        if !subagent.plan.isEmpty {
            checklist
        }
        if !node.tools.isEmpty {
            toolCalls
        }
        if !node.children.isEmpty {
            ForEach(ChatFocusView.subagentEntries(node.children, waitingToolIds: waitingToolIds)) { entry in
                switch entry {
                case .card(let child):
                    ChatSubagentCard(
                        node: child,
                        nested: true,
                        expandedItems: expandedItems,
                        waitingToolIds: waitingToolIds,
                        stopping: stopping,
                        canStop: canStop,
                        onToggle: onToggle,
                        onStop: onStop
                    )
                case .group(let id, let cards):
                    ChatSubagentGroup(
                        id: id,
                        cards: cards,
                        nested: true,
                        expandedItems: expandedItems,
                        waitingToolIds: waitingToolIds,
                        stopping: stopping,
                        canStop: canStop,
                        onToggle: onToggle,
                        onStop: onStop
                    )
                }
            }
        }
        if let result = subagent.result, !result.isEmpty {
            ChatClampedMarkdown(
                text: result,
                cacheKey: key("result"),
                expanded: isOpen("result"),
                onToggle: { onToggle(key("result")) }
            )
        }
        if subagent.canCancel {
            Button("Stop") { onStop(subagent.subagentId) }
                .buttonStyle(PixelButtonStyle(variant: .dangerGhost, size: .small))
                .disabled(!canStop || stopping.contains(subagent.subagentId))
                .accessibilityLabel("Stop \(subagent.title)")
                .frame(maxWidth: .infinity, alignment: .trailing)
        }
    }

    /// `chevron`: nil when the card cannot collapse, else whether it is open.
    private func header(chevron: Bool?) -> some View {
        HStack(alignment: .center, spacing: 10) {
            Image(systemName: ChatToolStyle.icon("think"))
                .font(.subheadline)
                .foregroundStyle(colors.textMuted)
                .frame(width: 20)
            VStack(alignment: .leading, spacing: 2) {
                Text(subagent.title)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(colors.text)
                    .lineLimit(1)
                if let description = subagent.description, !description.isEmpty {
                    Text(description)
                        .font(.caption)
                        .foregroundStyle(colors.textMuted)
                        .lineLimit(1)
                }
                if chevron == false, let summary {
                    summary
                        .font(.caption)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 4)
            if let chip = Self.stateChip(subagent) {
                HStack(spacing: 6) {
                    if subagent.isRunning {
                        PixelLoadingBlock(width: 7, height: 12)
                    }
                    PixelChip(chip.label, .status(chip.tone))
                }
            }
            if let chevron {
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(colors.gray)
                    .rotationEffect(.degrees(chevron ? 90 : 0))
            }
        }
        .frame(minHeight: 44)
        .accessibilityElement(children: .combine)
    }


    private var checklist: some View {
        let open = isOpen("plan")
        let done = subagent.plan.filter { $0.status == "completed" }.count
        return VStack(alignment: .leading, spacing: 6) {
            sectionToggle(
                label: Text("Checklist \(done)/\(subagent.plan.count)").foregroundStyle(colors.textMuted),
                open: open
            ) { onToggle(key("plan")) }
            if open {
                ChatPlanEntries(plan: subagent.plan)
                    .padding(.leading, 4)
            }
        }
    }

    private var toolCalls: some View {
        let open = isOpen("tools") || node.tools.contains { waitingToolIds.contains($0.id) }
        let count = node.tools.count
        let counted = Text(count == 1 ? "1 tool call" : "\(count) tool calls").foregroundStyle(colors.textMuted)
        var label = counted
        if subagent.isRunning, let newest = node.tools.last, case .tool(let call) = newest.body {
            let title = strippedTitle(call.title)
            label = Text("\(counted)\(Text(" · ").foregroundStyle(colors.textMuted))\(Text(title.isEmpty ? "Tool call" : title).foregroundStyle(colors.text))")
        }
        return VStack(alignment: .leading, spacing: 6) {
            sectionToggle(label: label, open: open) { onToggle(key("tools")) }
            if open {
                ForEach(node.tools) { item in
                    if case .tool(let call) = item.body {
                        ChatToolRow(
                            id: item.id,
                            tool: ownTool(call),
                            expanded: expandedItems.contains(item.id),
                            waitingForApproval: waitingToolIds.contains(item.id),
                            onToggle: { onToggle(item.id) }
                        )
                    }
                }
            }
        }
    }

    private func ownTool(_ call: ChatToolCall) -> ChatToolCall {
        var own = call
        own.title = strippedTitle(call.title)
        return own
    }

    private func strippedTitle(_ title: String) -> String {
        let prefix = "\(subagent.title): "
        return title.hasPrefix(prefix) ? String(title.dropFirst(prefix.count)) : title
    }

    private func sectionToggle(label: Text, open: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                label
                    .font(.footnote)
                    .lineLimit(1)
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(colors.gray)
                    .rotationEffect(.degrees(open ? 90 : 0))
                Spacer(minLength: 0)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(open ? "Collapse" : "Expand")
    }

    static func stateChip(_ subagent: ChatSubagent) -> (label: String, tone: PixelTone)? {
        switch subagent.state {
        case "running": return ("Running", .accent)
        case "requires_action": return ("Needs you", .warning)
        case "idle":
            switch subagent.stopReason {
            case "cancelled": return ("Stopped", .muted)
            case "error": return ("Failed", .danger)
            default: return ("Done", .ok)
            }
        default: return nil
        }
    }
}

/// Two or more subagents behind one head: how many, and how many run, are
/// done or failed. Open or closed by `id` in the model's expanded set.
struct ChatSubagentGroup: View, Equatable {
    let id: String
    let cards: [ChatSubagentNode]
    let nested: Bool
    let expandedItems: Set<String>
    let waitingToolIds: Set<String>
    let stopping: Set<String>
    let canStop: Bool
    let onToggle: (String) -> Void
    let onStop: (String) -> Void

    nonisolated static func == (lhs: ChatSubagentGroup, rhs: ChatSubagentGroup) -> Bool {
        lhs.id == rhs.id && lhs.cards == rhs.cards && lhs.nested == rhs.nested && lhs.expandedItems == rhs.expandedItems
            && lhs.waitingToolIds == rhs.waitingToolIds && lhs.stopping == rhs.stopping && lhs.canStop == rhs.canStop
    }

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        let open = expandedItems.contains(id)
        let summary = ChatFocusView.subagentGroupSummary(cards)
        VStack(alignment: .leading, spacing: 8) {
            Button { onToggle(id) } label: {
                HStack(alignment: .center, spacing: 10) {
                    Group {
                        if cards.contains(where: { $0.subagent.isRunning }) {
                            PixelLoadingBlock(width: 7, height: 12)
                        } else {
                            Image(systemName: ChatToolStyle.icon("think"))
                                .font(.subheadline)
                                .foregroundStyle(colors.textMuted)
                        }
                    }
                    .frame(width: 20)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(ChatFocusView.subagentsLabel(cards.count))
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(colors.text)
                            .lineLimit(1)
                        if !summary.isEmpty {
                            Text(summary)
                                .font(.caption)
                                .foregroundStyle(colors.textMuted)
                                .lineLimit(1)
                        }
                    }
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(colors.gray)
                        .rotationEffect(.degrees(open ? 90 : 0))
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
                .accessibilityElement(children: .combine)
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Collapse" : "Expand")
            if open {
                ForEach(cards, id: \.item.id) { card in
                    ChatSubagentCard(
                        node: card,
                        nested: true,
                        expandedItems: expandedItems,
                        waitingToolIds: waitingToolIds,
                        stopping: stopping,
                        canStop: canStop,
                        onToggle: onToggle,
                        onStop: onStop
                    )
                }
            }
        }
        .padding(nested
            ? EdgeInsets(top: 8, leading: 10, bottom: 8, trailing: 10)
            : EdgeInsets(top: 10, leading: 12, bottom: 12, trailing: 12))
        .background(nested ? colors.surface : colors.bg2)
        .pixelRing(colors.surface2)
        .padding(.leading, nested ? 8 : 0)
    }
}

/// A subagent's task, clamped to 3 lines; a toggle only when the clamp hides text.
private struct ChatSubagentTask: View {
    let text: String
    let open: Bool
    let onToggle: () -> Void

    @Environment(\.mobaideColors) private var colors
    @State private var shownHeight: CGFloat = 0
    @State private var fullHeight: CGFloat = 0

    private var overflows: Bool { fullHeight > shownHeight + 1 }

    @ViewBuilder
    var body: some View {
        let label = Text(text)
            .font(.footnote)
            .foregroundStyle(colors.textMuted)
            .lineLimit(open ? nil : 3)
            .multilineTextAlignment(.leading)
            .frame(maxWidth: .infinity, alignment: .leading)
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { shownHeight = $0 }
            .background(alignment: .topLeading) {
                Text(text)
                    .font(.footnote)
                    .fixedSize(horizontal: false, vertical: true)
                    .hidden()
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { fullHeight = $0 }
            }
        if open || overflows {
            Button(action: onToggle) {
                label.contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint(open ? "Collapse" : "Expand")
        } else {
            label
        }
    }
}

/// Markdown clamped to about six lines, with Show more / Show less when it is longer.
private struct ChatClampedMarkdown: View {
    let text: String
    let cacheKey: String
    let expanded: Bool
    let onToggle: () -> Void

    @Environment(\.mobaideColors) private var colors
    @ScaledMetric(relativeTo: .body) private var lineHeight: CGFloat = 22
    @State private var fullHeight: CGFloat = 0

    private var clampHeight: CGFloat { lineHeight * 6 }
    private var overflows: Bool { fullHeight > clampHeight + 1 }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ChatMarkdownView(text: text, cacheKey: cacheKey)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { fullHeight = $0 }
                .frame(maxWidth: .infinity, maxHeight: expanded || !overflows ? nil : clampHeight, alignment: .topLeading)
                .clipped()
            if overflows {
                Button(expanded ? "Show less" : "Show more", action: onToggle)
                    .font(.footnote)
                    .foregroundStyle(colors.accent)
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                    .buttonStyle(.plain)
            }
        }
    }
}

/// A mono, muted line with a copy button (paths, ids).
struct ChatCopyableLine: View {
    let text: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        HStack(spacing: 4) {
            Text(text)
                .font(.caption.monospaced())
                .foregroundStyle(colors.textMuted)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
            Spacer(minLength: 4)
            Button {
                Clipboard.copy(text)
                UIImpactFeedbackGenerator(style: .light).impactOccurred()
            } label: {
                Image(systemName: "doc.on.doc")
                    .font(.caption)
                    .foregroundStyle(colors.accent)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Copy \(text)")
        }
    }
}

struct ChatContentPartView: View {
    let part: ChatContentPart
    let cacheKey: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        switch part {
        case .text(let text, let truncated):
            VStack(alignment: .leading, spacing: 4) {
                ChatMarkdownView(text: text, cacheKey: cacheKey, textStyle: .callout)
                if truncated {
                    Text("Output truncated")
                        .font(.caption)
                        .foregroundStyle(colors.textMuted)
                }
            }
        case .diff(let diff):
            ChatDiffView(diff: diff)
        case .image(_, let data):
            if let data {
                ChatInlineImage(base64: data, cacheKey: cacheKey)
            } else {
                ChatResourceRow(icon: "photo", title: "Image", detail: nil, url: nil)
            }
        case .link(let uri, let name):
            ChatResourceRow(icon: "link", title: name ?? uri, detail: name == nil ? nil : uri, url: Self.safeURL(uri))
        case .resource(let uri, let name, let text):
            VStack(alignment: .leading, spacing: 4) {
                ChatResourceRow(icon: "doc", title: name ?? uri, detail: name == nil ? nil : uri, url: Self.safeURL(uri))
                if let text, !text.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        Text(text.split(separator: "\n", omittingEmptySubsequences: false).prefix(20).joined(separator: "\n"))
                            .font(.caption.monospaced())
                            .foregroundStyle(colors.text)
                            .fixedSize(horizontal: true, vertical: false)
                            .padding(8)
                    }
                    .background(colors.surface)
                    .pixelRing(colors.surface2)
                }
            }
        case .terminal:
            ChatResourceRow(icon: "terminal", title: "Terminal output", detail: nil, url: nil)
        }
    }

    static func safeURL(_ uri: String) -> URL? {
        guard let url = URL(string: uri), let scheme = url.scheme?.lowercased(),
              ["http", "https", "mailto"].contains(scheme)
        else { return nil }
        return url
    }
}

/// An agent image part, decoded off the main actor; an oversized one shows a
/// row instead of being decoded.
private struct ChatInlineImage: View {
    let base64: String
    let cacheKey: String
    /// The content, not just its length: an update may replace the image at
    /// this index with another of the same size. Hashed once per view value.
    private let fingerprint: String

    init(base64: String, cacheKey: String) {
        self.base64 = base64
        self.cacheKey = cacheKey
        fingerprint = "\(base64.utf8.count):\(base64.hashValue)"
    }

    private static let maxSide: CGFloat = 280

    @Environment(\.mobaideColors) private var colors
    @Environment(\.displayScale) private var displayScale
    @State private var decoded: (key: String, outcome: ChatImageDecoder.Outcome)?

    /// Decoded at the drawn size, not the source size, so the cache holds many.
    private var maxPixelSize: Int { Int((Self.maxSide * displayScale).rounded(.up)) }

    private var key: String { "\(cacheKey)|\(fingerprint)|\(maxPixelSize)" }

    private var outcome: ChatImageDecoder.Outcome? {
        if let decoded, decoded.key == key { return decoded.outcome }
        return ChatImageCache.outcome(for: key)
    }

    var body: some View {
        Group {
            switch outcome {
            case .image(let image)?:
                Image(uiImage: image)
                    .resizable()
                    .scaledToFit()
                    .frame(maxWidth: Self.maxSide, maxHeight: Self.maxSide, alignment: .leading)
                    .pixelRing(colors.surface2)
                    .accessibilityLabel("Image")
            case .tooLarge?:
                ChatResourceRow(icon: "photo", title: "Image too large", detail: nil, url: nil)
            case .invalid?:
                ChatResourceRow(icon: "photo", title: "Image", detail: nil, url: nil)
            case nil:
                PixelLoadingBlock(width: 8, height: 14)
                    .frame(width: 120, height: 80)
                    .background(colors.surface)
                    .pixelRing(colors.surface2)
                    .accessibilityLabel("Loading image")
            }
        }
        .task(id: key) {
            let key = self.key
            if let cached = ChatImageCache.outcome(for: key) {
                decoded = (key, cached)
                return
            }
            let outcome = await ChatImageDecoder.decode(base64: base64, maxPixelSize: maxPixelSize)
            guard !Task.isCancelled else { return }
            ChatImageCache.store(outcome, for: key)
            decoded = (key, outcome)
        }
    }
}

private struct ChatResourceRow: View {
    let icon: String
    let title: String
    let detail: String?
    let url: URL?

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        let row = HStack(spacing: 8) {
            Image(systemName: icon)
                .foregroundStyle(colors.textMuted)
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(.footnote)
                    .foregroundStyle(url == nil ? colors.text : colors.accent)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if let detail {
                    Text(detail)
                        .font(.caption2.monospaced())
                        .foregroundStyle(colors.textMuted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(8)
        .background(colors.surface)
        .pixelRing(colors.surface2)
        if let url {
            Link(destination: url) { row }
        } else {
            row
        }
    }
}

struct ChatNoticeRow: View {
    let severity: String
    let title: String
    let text: String

    @Environment(\.mobaideColors) private var colors

    private var tone: PixelTone {
        switch severity {
        case "warning": return .warning
        case "error": return .danger
        case "info": return .accent
        default: return .muted
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: severity == "error" ? "exclamationmark.octagon" : severity == "warning" ? "exclamationmark.triangle" : "info.circle")
                .foregroundStyle(colors.color(tone))
            VStack(alignment: .leading, spacing: 3) {
                if !title.isEmpty {
                    Text(title)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(tone == .muted ? colors.text : colors.color(tone))
                }
                if !text.isEmpty {
                    SelectableText(text, style: .footnote, color: colors.textMuted)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
        .background(colors.surface)
        .pixelRing(colors.ring(tone))
        .accessibilityElement(children: .combine)
    }
}

struct ChatCompactionRow: View {
    let id: String
    let status: String
    let text: String
    let expanded: Bool
    let onToggle: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button(action: onToggle) {
                HStack(spacing: 8) {
                    Rectangle().fill(colors.surface2).frame(height: PixelMetrics.ring)
                    Text(status == "failed" ? "Compaction failed" : "Context compacted")
                        .font(.caption)
                        .foregroundStyle(status == "failed" ? colors.danger : colors.textMuted)
                        .fixedSize()
                    if status == "in_progress" {
                        PixelLoadingBlock(width: 6, height: 10)
                    }
                    Rectangle().fill(colors.surface2).frame(height: PixelMetrics.ring)
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(text.isEmpty)
            .accessibilityHint(text.isEmpty ? "" : (expanded ? "Hide the summary" : "Show the summary"))
            if expanded, !text.isEmpty {
                ChatMarkdownView(text: text, cacheKey: id, muted: true, textStyle: .callout)
            }
        }
    }
}

struct ChatErrorRow: View {
    let text: String
    let canRestart: Bool
    let onRestart: () -> Void

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(colors.danger)
                SelectableText(text, style: .footnote, color: colors.danger)
                Spacer(minLength: 0)
            }
            if canRestart {
                Button("Restart", action: onRestart)
                    .buttonStyle(.pixelSmall)
            }
        }
        .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
        .background(colors.danger.opacity(0.08))
        .pixelRing(colors.danger)
    }
}
