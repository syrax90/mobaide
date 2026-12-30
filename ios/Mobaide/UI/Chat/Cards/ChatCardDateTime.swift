import SwiftUI

/// Shows the picked date and time; a tap opens the picker in a sheet, and only
/// Done changes the value.
struct ChatCardDateTimeView: View {
    let input: ChatCardDateTimeInput
    let spoken: ChatCardAccessibility?
    let scope: ChatCardScope

    @Environment(\.mobaideColors) private var colors
    @Environment(ChatCardPickerHost.self) private var host: ChatCardPickerHost?

    private var name: String { spoken?.label ?? input.label }

    private var date: Date? {
        guard case .text(let text)? = scope.value(input.path) else { return nil }
        return ChatCardWallClock.date(text, input)
    }

    private var prompt: String {
        switch (input.hasDate, input.hasTime) {
        case (true, true): return "Choose a date and time"
        case (true, false): return "Choose a date"
        default: return "Choose a time"
        }
    }

    var body: some View {
        let shown = date.map { ChatCardWallClock.display($0, input) } ?? prompt
        VStack(alignment: .leading, spacing: 4) {
            ChatCardFieldLabel(text: input.label)
                .accessibilityHidden(true)
            HStack(spacing: 0) {
                Button(action: open) {
                    HStack(spacing: 10) {
                        Image(systemName: input.hasDate ? "calendar" : "clock")
                            .foregroundStyle(colors.textMuted)
                        Text(shown)
                            .foregroundStyle(date == nil || scope.locked ? colors.gray : colors.text)
                        Spacer(minLength: 0)
                    }
                    .font(.body)
                    .padding(EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 12))
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(name)
                .accessibilityValue(shown)
                .accessibilityHint(spoken?.description ?? "")
                .accessibilityIdentifier("chat-card-date-time")
                if date != nil {
                    Button {
                        scope.set(input.path, .text(""))
                    } label: {
                        Image(systemName: "xmark")
                            .font(.footnote.weight(.semibold))
                            .foregroundStyle(scope.locked ? colors.gray : colors.textMuted)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Clear \(name)")
                }
            }
            .background(colors.surface)
            .pixelRing(colors.gray)
            .disabled(scope.locked)
        }
    }

    private func open() {
        host?.request = ChatCardPickerRequest(input: input, start: date ?? ChatCardWallClock.now()) { picked in
            guard !scope.state.sent else { return }
            scope.set(input.path, .text(ChatCardWallClock.text(picked, input)))
        }
    }
}

struct ChatCardPickerRequest: Identifiable {
    let id = UUID()
    let input: ChatCardDateTimeInput
    let start: Date
    let onPick: @MainActor (Date) -> Void
}

/// The open date picker of a timeline's cards. The timeline presents it, not
/// the row: a row that scrolls away would close it, and a DatePicker in a row
/// never opens its calendar under the timeline's long press.
@MainActor
@Observable
final class ChatCardPickerHost {
    var request: ChatCardPickerRequest?
}

struct ChatCardPickerPresenter: ViewModifier {
    @State private var host = ChatCardPickerHost()

    func body(content: Content) -> some View {
        @Bindable var host = host
        content
            .environment(host)
            .sheet(item: $host.request) { ChatCardPickerSheet(request: $0) }
    }
}

private struct ChatCardPickerSheet: View {
    let request: ChatCardPickerRequest

    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.mobaideColors) private var colors
    @State private var date: Date

    init(request: ChatCardPickerRequest) {
        self.request = request
        _date = State(initialValue: request.start)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                picker
                    .labelsHidden()
                    .environment(\.calendar, ChatCardWallClock.calendar)
                    .environment(\.timeZone, ChatCardWallClock.calendar.timeZone)
                    // The calendar writes today in white on the tint: the dark accent is too light for it.
                    .tint(colorScheme == .dark ? .purple : colors.accent)
                    .frame(maxWidth: .infinity)
                    .padding(16)
            }
            .pixelScreenBackground()
            .navigationTitle(request.input.label)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        request.onPick(date)
                        dismiss()
                    }
                    .accessibilityIdentifier("chat-card-picker-done")
                }
            }
        }
        .pixelSheet()
        .presentationDetents(request.input.hasDate ? [.height(560), .large] : [.medium])
    }

    @ViewBuilder
    private var picker: some View {
        if request.input.hasDate {
            DatePicker(
                request.input.label,
                selection: $date,
                displayedComponents: request.input.hasTime ? [.date, .hourAndMinute] : .date
            )
            .datePickerStyle(.graphical)
        } else {
            DatePicker(request.input.label, selection: $date, displayedComponents: .hourAndMinute)
                .datePickerStyle(.wheel)
        }
    }
}

/// The wall-clock value of a DateTimeInput as a Date and back, always through
/// UTC: in the device's own zone an hour that a clock change skips would move.
enum ChatCardWallClock {
    static let calendar: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.locale = .current
        calendar.firstWeekday = Calendar.current.firstWeekday
        calendar.timeZone = .gmt
        return calendar
    }()

    /// Nil for a value the input cannot hold.
    static func date(_ text: String, _ input: ChatCardDateTimeInput) -> Date? {
        guard let text = input.valid(text) else { return nil }
        let numbers = text.split(whereSeparator: { "-T:".contains($0) }).compactMap { Int($0) }
        let day = input.hasDate ? Array(numbers.prefix(3)) : [2001, 1, 1]
        let time = input.hasTime ? Array(numbers.suffix(2)) : [0, 0]
        return calendar.date(from: DateComponents(
            year: day[0], month: day[1], day: day[2], hour: time[0], minute: time[1]
        ))
    }

    static func text(_ date: Date, _ input: ChatCardDateTimeInput) -> String {
        let parts = calendar.dateComponents([.year, .month, .day, .hour, .minute], from: date)
        func digits(_ number: Int?, _ width: Int) -> String {
            let text = String(number ?? 0)
            return String(repeating: "0", count: max(width - text.count, 0)) + text
        }
        let day = [digits(parts.year, 4), digits(parts.month, 2), digits(parts.day, 2)].joined(separator: "-")
        let time = [digits(parts.hour, 2), digits(parts.minute, 2)].joined(separator: ":")
        return [input.hasDate ? day : nil, input.hasTime ? time : nil].compactMap { $0 }.joined(separator: "T")
    }

    /// date as the user's region writes it.
    static func display(_ date: Date, _ input: ChatCardDateTimeInput) -> String {
        date.formatted(Date.FormatStyle(
            date: input.hasDate ? .abbreviated : .omitted,
            time: input.hasTime ? .shortened : .omitted,
            calendar: calendar,
            timeZone: calendar.timeZone
        ))
    }

    /// The device's wall clock, read as if it were UTC.
    static func now() -> Date {
        var device = Calendar(identifier: .gregorian)
        device.timeZone = .current
        let parts = device.dateComponents([.year, .month, .day, .hour, .minute], from: Date())
        return calendar.date(from: parts) ?? Date()
    }
}
