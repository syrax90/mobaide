import Observation
import SwiftUI

/// "Allow previews" for the connected agent, and its open previews with Stop.
/// `agent_settings.changed` keeps the value fresh in `AgentSettingsRepository`,
/// `previews.changed` keeps the previews fresh in `PreviewRepository`, and
/// `KeepAwakeModel.load()` probes the capability for the screen.
@MainActor
@Observable
final class PreviewsSettingModel {
    enum SaveError: Equatable { case failed, secureChannelRequired }

    /// One open preview. `session` names the session that opened it, or says
    /// that it is closed; nil while the agent has not sent its session list.
    struct OpenPreview: Equatable, Identifiable {
        let id: String
        let port: Int
        let session: String?
        let openedAt: Date?
    }

    /// What the section shows under the switch.
    enum Content: Equatable {
        /// Not read yet, or the switch itself says that previews are off.
        case hidden
        case unreachable
        case strict
        case relayUnsupported
        case open([OpenPreview])
    }

    private struct StopFailure {
        let id: String
        let text: String?
    }

    /// The value being saved: the switch shows it until the agent answers.
    private(set) var saving: Bool?
    /// The agent is in strict mode: nothing is saved until the user accepts that previews are not encrypted.
    private(set) var asking = false
    private(set) var saveError: SaveError?
    /// The preview that is closing; every Stop waits for it.
    private(set) var stoppingId: String?
    private var stopFailure: StopFailure?
    private(set) var listFailed = false
    /// Nil until the agent sent its session list.
    private var sessions: [SessionResponse]?
    let agentName: String

    @ObservationIgnored private let repository: AgentSettingsRepository
    @ObservationIgnored private let previewRepository: PreviewRepository
    @ObservationIgnored private let sessionRepository: SessionRepository

    init(
        repository: AgentSettingsRepository,
        previewRepository: PreviewRepository,
        sessionRepository: SessionRepository,
        agentName: String
    ) {
        self.repository = repository
        self.previewRepository = previewRepository
        self.sessionRepository = sessionRepository
        self.agentName = agentName
    }

    convenience init(container: AppContainer, agentName: String) {
        self.init(
            repository: container.agentSettingsRepository,
            previewRepository: container.previewRepository,
            sessionRepository: container.sessionRepository,
            agentName: agentName
        )
    }

    /// The agent has the switch and has sent its value.
    var visible: Bool { repository.previewsSettingOffered && repository.settings?.previews != nil }

    var allowed: Bool { repository.settings?.previews?.allowed == true }

    var content: Content {
        guard let previews = previewRepository.state else { return listFailed ? .unreachable : .hidden }
        guard previews.enabled else {
            switch previews.reason {
            case PreviewsResponse.reasonPreviewsOff: return .hidden
            case PreviewsResponse.reasonStrictMode:
                // A switch that also works in strict mode says it itself.
                return repository.previewsStrictOffered && !allowed ? .hidden : .strict
            default: return .relayUnsupported
            }
        }
        return .open(previews.grants.map { grant in
            OpenPreview(
                id: grant.id,
                port: grant.port,
                session: grant.session_id.flatMap(sessionName),
                openedAt: ChatDates.parse(grant.created_at)
            )
        })
    }

    /// The error of the last Stop, until its preview is gone.
    var stopError: String? {
        guard let stopFailure, previewRepository.state?.grants.contains(where: { $0.id == stopFailure.id }) == true
        else { return nil }
        return stopFailure.text
    }

    func setAllowed(_ on: Bool) {
        guard saving == nil else { return }
        send(on, acceptUnencrypted: false)
    }

    func confirmConsent() {
        guard asking else { return }
        asking = false
        send(true, acceptUnencrypted: true)
    }

    func dismissConsent() {
        guard asking else { return }
        asking = false
        saving = nil
    }

    private func send(_ on: Bool, acceptUnencrypted: Bool) {
        saving = on
        saveError = nil
        Task {
            do {
                try await repository.setPreviewsAllowed(on, acceptUnencrypted: acceptUnencrypted)
            } catch {
                if !acceptUnencrypted, PreviewCopy.isConsentRequired(error) {
                    asking = true
                    return
                }
                saveError = PreviewCopy.isSecureFirst(error) ? .secureChannelRequired : .failed
            }
            saving = nil
        }
    }

    /// Reads the open previews and follows the session list. The screen runs it
    /// while the section shows: a task of a row stops when the row scrolls away.
    func observe() async {
        guard visible else { return }
        async let read: Void = loadOpenPreviews()
        async let list: Void = observeSessions()
        async let synced: Void = observeSessionsSynced()
        _ = await (read, list, synced)
    }

    func loadOpenPreviews() async {
        do {
            try await previewRepository.list(sessionId: nil)
            listFailed = false
        } catch {
            // The screen went away during the read: the computer did not fail.
            guard !Task.isCancelled else { return }
            listFailed = true
        }
    }

    func observeSessions() async {
        for await _ in sessionRepository.sessions() { readSessions() }
    }

    func observeSessionsSynced() async {
        for await _ in sessionRepository.sessionsSyncedStates() { readSessions() }
    }

    /// Closes one open preview, whether or not its session still runs.
    func stop(_ preview: OpenPreview) {
        guard stoppingId == nil else { return }
        stoppingId = preview.id
        stopFailure = nil
        Task {
            do {
                try await previewRepository.stop(grantId: preview.id)
            } catch {
                stopFailure = StopFailure(
                    id: preview.id,
                    text: PreviewCopy.isSecureFirst(error)
                        ? PreviewCopy.secureFirstSetting
                        : PreviewCopy.stopErrorText(error, port: preview.port)
                )
            }
            await loadOpenPreviews()
            stoppingId = nil
        }
    }

    private func readSessions() {
        sessions = sessionRepository.sessionsSynced ? sessionRepository.currentSessions : nil
    }

    private func sessionName(_ id: String) -> String? {
        guard let sessions else { return nil }
        guard let session = sessions.first(where: { $0.session_id == id }) else { return PreviewCopy.sessionClosed }
        return SessionDisplay.dialogLabel(session, customTypeNames: [:])
    }
}

/// The dev-server previews of the computer: the "Allow previews" switch, and
/// every open preview with Stop (Android `PreviewsSettingSection`, web
/// `PreviewsSetting`). A preview outlives the session that opened it, so this
/// is the place to stop one without a session.
struct PreviewsSettingSection: View {
    let model: PreviewsSettingModel

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        if model.visible {
            Section {
                allowRow
                openPreviews
            } header: {
                PixelSectionHeader(PreviewCopy.settingTitle)
            }
            .pixelFormSection()
        }
    }

    private var allowRow: some View {
        VStack(alignment: .leading, spacing: 6) {
            Toggle(isOn: binding) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(PreviewCopy.allowLabel)
                    hint(PreviewCopy.allowHint(model.agentName))
                }
            }
            .disabled(model.saving != nil)
            .accessibilityIdentifier("previews_setting_checkbox")
            if let saveErrorText {
                errorNote(saveErrorText)
                    .accessibilityIdentifier("previews_setting_error")
            }
        }
        .padding(.vertical, 4)
        .onChange(of: saveErrorText) { _, text in
            if let text { AccessibilityNotification.Announcement(text).post() }
        }
        .alert(PreviewCopy.consentTitle, isPresented: consentPresented) {
            Button(PreviewCopy.consentConfirm, role: .destructive) { model.confirmConsent() }
            Button("Cancel", role: .cancel) { model.dismissConsent() }
        } message: {
            Text(PreviewCopy.consent)
        }
    }

    @ViewBuilder
    private var openPreviews: some View {
        switch model.content {
        case .hidden: EmptyView()
        case .unreachable: status(PreviewCopy.unreachable)
        case .strict: status(PreviewCopy.strict)
        case .relayUnsupported: status(PreviewCopy.relayUnsupported)
        case .open(let previews): openList(previews)
        }
    }

    private func openList(_ previews: [PreviewsSettingModel.OpenPreview]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(PreviewCopy.openPreviews)
                .sectionHeading()
                .accessibilityAddTraits(.isHeader)
            if previews.isEmpty {
                hint(PreviewCopy.noGrants)
            } else {
                // "Opened 5 min ago" moves on by itself.
                TimelineView(.periodic(from: .now, by: 60)) { timeline in
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(previews) { row($0, now: timeline.date) }
                    }
                }
                hint(PreviewCopy.openHint)
            }
            if let error = model.stopError {
                errorNote(error)
                    .accessibilityIdentifier("open_previews_error")
            }
        }
        .padding(.vertical, 4)
        .onChange(of: model.stopError) { _, text in
            if let text { AccessibilityNotification.Announcement(text).post() }
        }
    }

    private func row(_ preview: PreviewsSettingModel.OpenPreview, now: Date) -> some View {
        let opened = preview.openedAt.map { PreviewCopy.opened(ChatDates.relative($0, now: now)) }
        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(PreviewCopy.portName(preview.port))
                    .foregroundStyle(colors.text)
                hint([preview.session, opened].compactMap(\.self).joined(separator: " · "))
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine)
            Button(PreviewCopy.stop) { model.stop(preview) }
                .buttonStyle(PixelButtonStyle(variant: .dangerGhost, size: .small))
                .disabled(model.stoppingId != nil)
                .accessibilityLabel(PreviewCopy.stopLabel(preview.port))
                .accessibilityIdentifier("open_preview_stop_\(preview.id)")
        }
        .frame(minHeight: 44)
    }

    private func hint(_ text: String) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(colors.textMuted)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func status(_ text: String) -> some View {
        hint(text)
            .accessibilityIdentifier("open_previews_status")
    }

    private func errorNote(_ text: String) -> some View {
        Text(text)
            .font(.caption)
            .foregroundStyle(colors.danger)
            .fixedSize(horizontal: false, vertical: true)
    }

    private var saveErrorText: String? {
        switch model.saveError {
        case .failed: PreviewCopy.allowSaveFailed(model.agentName)
        case .secureChannelRequired: PreviewCopy.secureFirstSetting
        case nil: nil
        }
    }

    // SwiftUI writes this false before a button's action runs: the actions change the model.
    private var consentPresented: Binding<Bool> {
        Binding(get: { model.asking }, set: { _ in })
    }

    private var binding: Binding<Bool> {
        Binding(
            get: { model.saving ?? model.allowed },
            set: { model.setAllowed($0) }
        )
    }
}
