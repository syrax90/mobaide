import SwiftUI

/// The dev-server previews of the session's computer. The Safari sheet is attached
/// here too: a sheet presented from the screen underneath would collide with this one.
struct PreviewSheet: View {
    @Bindable var model: PreviewModel
    let onOpenAgentSettings: () -> Void
    let onSecure: () -> Void

    private static let failureId = "failure"

    @State private var portText = ""
    @State private var detent = PresentationDetent.medium
    @FocusState private var portFocused: Bool
    @Environment(\.mobaideColors) private var colors

    var body: some View {
        NavigationStack {
            ScrollViewReader { scroll in
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        content
                        Text(PreviewCopy.note)
                            .font(.footnote)
                            .foregroundStyle(colors.textMuted)
                    }
                    .padding(16)
                }
                // The refusal of an Open shows below the lists: at half height it is off screen.
                .onChange(of: model.error) { _, error in
                    guard error != nil else { return }
                    withAnimation {
                        detent = .large
                        scroll.scrollTo(Self.failureId, anchor: .bottom)
                    }
                }
            }
            .pixelScreenBackground()
            .navigationTitle(PreviewCopy.title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button(PreviewCopy.close) { model.closeSheet() }
                }
            }
        }
        .pixelSheet()
        .presentationDetents([.medium, .large], selection: $detent)
        .task(id: model.agent == .yes && model.launchPage == nil) { await model.pollWhileOpen() }
        .sheet(item: $model.launchPage) { page in
            SafariView(url: page.url).ignoresSafeArea()
        }
        .accessibilityIdentifier("preview_sheet")
    }

    @ViewBuilder
    private var content: some View {
        switch model.content {
        case .checking:
            status(PreviewCopy.checking)
        case .unreachable:
            status(PreviewCopy.unreachable, error: true)
            Button(PreviewCopy.retry) { model.retry() }
                .buttonStyle(PixelButtonStyle())
                .accessibilityIdentifier("preview_retry")
        case .outdated:
            status(PreviewCopy.outdated)
        case .strict(canAllow: true):
            offStatus(PreviewCopy.strictOptIn)
        case .strict(canAllow: false):
            status(PreviewCopy.strict)
        case .relayUnsupported:
            status(PreviewCopy.relayUnsupported)
        case .off:
            offStatus(PreviewCopy.off)
        case .ready(let candidates, let grants):
            ready(candidates: candidates, grants: grants)
        }
    }

    @ViewBuilder
    private func ready(candidates: [PreviewCandidate], grants: [PreviewGrant]) -> some View {
        let busy = model.openingPort != nil
        Text(PreviewCopy.detected).sectionHeading()
        if candidates.isEmpty {
            hint(PreviewCopy.noCandidates)
        } else {
            ForEach(candidates, id: \.port) { candidate in
                row(port: candidate.port, detail: candidate.process_name) {
                    openButton(port: candidate.port, busy: busy)
                        .accessibilityIdentifier("preview_candidate_\(candidate.port)")
                }
            }
        }
        Text(PreviewCopy.openPreviews).sectionHeading()
        if grants.isEmpty {
            hint(PreviewCopy.noGrants)
        } else {
            ForEach(grants) { grant in
                row(port: grant.port, detail: nil) {
                    openButton(port: grant.port, busy: busy)
                        .accessibilityIdentifier("preview_grant_open_\(grant.id)")
                    Button(PreviewCopy.stop) { model.stop(grant) }
                        .buttonStyle(PixelButtonStyle(variant: .dangerGhost, size: .small))
                        .disabled(model.stoppingGrant != nil)
                        .accessibilityLabel(PreviewCopy.stopLabel(grant.port))
                        .accessibilityIdentifier("preview_grant_stop_\(grant.id)")
                }
            }
        }
        Text(PreviewCopy.anotherPort).sectionHeading()
        HStack(spacing: 8) {
            TextField("5173", text: $portText)
                .keyboardType(.numberPad)
                .focused($portFocused)
                .pixelField(isInvalid: model.portError != nil, isFocused: portFocused)
                .accessibilityLabel(PreviewCopy.portLabel)
                .accessibilityIdentifier("preview_port_field")
                .onChange(of: portText) { _, _ in model.portError = nil }
            Button(PreviewCopy.open) {
                portFocused = false
                model.openTypedPort(portText)
            }
            .buttonStyle(PixelButtonStyle(variant: .primary))
            .disabled(busy)
            .accessibilityIdentifier("preview_port_open")
        }
        if let portError = model.portError {
            Text(portError)
                .font(.footnote)
                .foregroundStyle(colors.danger)
                .accessibilityIdentifier("preview_port_error")
        }
        if model.secureFirst {
            secureFirstNotice
                .id(Self.failureId)
        } else if let error = model.error {
            PixelErrorBanner(error)
                .accessibilityIdentifier("preview_error")
                .id(Self.failureId)
        }
    }

    /// Why the computer refused this device, and the action that lets it in.
    private var secureFirstNotice: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(PreviewCopy.secureFirstTitle, systemImage: "lock.open")
                .font(.headline)
                .foregroundStyle(colors.warning)
            Text(PreviewCopy.secureFirst)
                .font(.callout)
                .foregroundStyle(colors.text)
                .fixedSize(horizontal: false, vertical: true)
            Button(SecureChannelCopy.secureAction, action: onSecure)
                .buttonStyle(.pixelPrimary)
                .accessibilityIdentifier("preview_secure_action")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .overlay(Rectangle().strokeBorder(colors.warning, lineWidth: 2))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("preview_secure_first")
    }

    private func row<Actions: View>(port: Int, detail: String?, @ViewBuilder actions: () -> Actions) -> some View {
        HStack(spacing: 8) {
            Text(String(port))
                .font(.body.monospaced().weight(.semibold))
                .foregroundStyle(colors.text)
            Text(detail ?? "")
                .font(.footnote)
                .foregroundStyle(colors.textMuted)
                .lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
            actions()
        }
        .frame(minHeight: 44)
    }

    private func openButton(port: Int, busy: Bool) -> some View {
        Button(model.openingPort == port ? PreviewCopy.opening : PreviewCopy.open) {
            model.open(port: port, path: nil)
        }
        .buttonStyle(PixelButtonStyle(size: .small))
        .disabled(busy)
        .accessibilityLabel("Open port \(port)")
    }

    private func hint(_ text: String) -> some View {
        Text(text)
            .font(.footnote)
            .foregroundStyle(colors.textMuted)
    }

    /// Previews are off, and the agent settings can turn them on.
    @ViewBuilder
    private func offStatus(_ text: String) -> some View {
        status(text)
        Button(PreviewCopy.offAction) {
            model.closeSheet()
            onOpenAgentSettings()
        }
        .buttonStyle(PixelButtonStyle())
        .accessibilityIdentifier("preview_off_action")
    }

    private func status(_ text: String, error: Bool = false) -> some View {
        Text(text)
            .foregroundStyle(error ? colors.danger : colors.text)
            .accessibilityIdentifier("preview_status")
    }
}

/// Preview for one session screen: the sheet, the Safari sheet of a launch
/// link opened from a chat link, and the Open preview / Open link alert.
/// An alert, not a confirmation dialog: iOS 26 shows those as a popover
/// anchored to the whole screen.
struct PreviewPresenter: ViewModifier {
    @Bindable var model: PreviewModel
    let onOpenAgentSettings: () -> Void
    let onSecure: () -> Void

    /// Runs `onSecure` once the sheet is gone: it opens another sheet, and
    /// SwiftUI drops a sheet presented while one closes.
    @State private var secureAfterSheet = false
    @Environment(\.openURL) private var openURL

    func body(content: Content) -> some View {
        content
            .sheet(isPresented: sheetPresented, onDismiss: {
                guard secureAfterSheet else { return }
                secureAfterSheet = false
                onSecure()
            }) {
                PreviewSheet(model: model, onOpenAgentSettings: onOpenAgentSettings) {
                    secureAfterSheet = true
                    model.closeSheet()
                }
            }
            .sheet(item: screenLaunchPage) { page in
                SafariView(url: page.url).ignoresSafeArea()
            }
            .alert(
                PreviewCopy.linkTitle,
                isPresented: linkPresented,
                presenting: model.link
            ) { pending in
                Button(PreviewCopy.openPreview) { model.openLinkPreview() }
                Button(PreviewCopy.openLink) {
                    model.dismissLink()
                    openURL(pending.url)
                }
                Button("Cancel", role: .cancel) { model.dismissLink() }
            } message: { pending in
                Text(pending.url.absoluteString + "\n\n" + PreviewCopy.linkHint(pending.link.port))
            }
            .alert(
                model.secureFirst ? PreviewCopy.secureFirstTitle : "Couldn’t open the preview",
                isPresented: linkErrorPresented,
                presenting: model.error
            ) { _ in
                if model.secureFirst {
                    Button(SecureChannelCopy.secureAction) {
                        model.dismissLink()
                        onSecure()
                    }
                    Button("Cancel", role: .cancel) { model.dismissLink() }
                } else {
                    Button("OK", role: .cancel) { model.dismissLink() }
                }
            } message: { error in
                Text(error)
            }
            .task { await model.refresh() }
    }

    /// A swipe-down closes the sheet the same way as its Close button.
    private var sheetPresented: Binding<Bool> {
        Binding(
            get: { model.sheetOpen },
            set: { if !$0 { model.closeSheet() } }
        )
    }

    /// A launch link from a chat link; one from the sheet shows over the sheet.
    private var screenLaunchPage: Binding<PreviewModel.LaunchPage?> {
        Binding(
            get: { model.sheetOpen ? nil : model.launchPage },
            set: { model.launchPage = $0 }
        )
    }

    // SwiftUI writes this false before a button's action runs: the alert
    // closes at once, and the model keeps the link until the call ends.
    private var linkPresented: Binding<Bool> {
        Binding(
            get: { model.link != nil && model.openingPort == nil && model.error == nil },
            set: { _ in }
        )
    }

    private var linkErrorPresented: Binding<Bool> {
        Binding(
            get: { !model.sheetOpen && model.link != nil && model.error != nil },
            set: { if !$0 { model.error = nil } }
        )
    }
}

/// The "Preview…" entry of a session's `⋯` menu: only when the relay offers previews.
struct PreviewMenuItem: View {
    let model: PreviewModel

    var body: some View {
        if model.menuVisible {
            Button {
                model.openSheet()
            } label: {
                Label(PreviewCopy.menu, systemImage: "safari")
            }
            .accessibilityIdentifier("preview_menu_item")
        }
    }
}
