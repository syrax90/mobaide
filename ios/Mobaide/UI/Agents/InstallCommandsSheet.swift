import SwiftUI

/// Install commands for a fresh agent host (Android `InstallCommandsSheet`).
/// Freely dismissable; shows both one-liners since the operator installs on a
/// different machine. iOS shares each via `ShareLink` (vs. Android's copy).
struct InstallCommandsSheet: View {
    let onDone: () -> Void

    private static let linuxMacOS = "curl -fsSL https://get.mobaide.com/install.sh | bash"
    private static let windows = "irm https://get.mobaide.com/install.ps1 | iex"
    private static let site = "mobaide.com"
    private static let siteURL = URL(string: "https://mobaide.com/#how")!

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    InstallSiteCard(site: Self.site, url: Self.siteURL)

                    Text("Or run one of these on the machine that should host the agent, then pair it here.")
                        .font(MobaideTypography.bodyLarge)
                        .foregroundStyle(colors.textMuted)

                    InstallCommandCard(title: "Linux / macOS", command: Self.linuxMacOS)
                    InstallCommandCard(title: "Windows (PowerShell)", command: Self.windows)
                }
                .padding()
            }
            .pixelScreenBackground()
            .navigationTitle("Install commands")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { onDone() }
                }
            }
        }
        .pixelSheet()
    }
}

/// Points the user to the website first: typing a long one-liner read off a
/// phone is error-prone, while the site lets them copy it on the computer.
private struct InstallSiteCard: View {
    let site: String
    let url: URL

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Label("Easiest: copy the commands on your computer", systemImage: "globe")
                .sectionHeading()
            Text("On the computer, open \(site) in a browser. "
                + "Every install command is there, ready to copy and paste into a terminal.")
                .font(.system(size: 14))
                .foregroundStyle(colors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
            HStack(alignment: .center, spacing: 8) {
                Text(site)
                    .font(MobaideTypography.dialogTitle)
                    .foregroundStyle(colors.accent)
                    .textSelection(.enabled)
                Spacer(minLength: 0)
                ShareLink(item: url) {
                    Image(systemName: "square.and.arrow.up")
                        .font(.system(size: 16))
                        .foregroundStyle(colors.accent)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("Share the \(site) link")
            }
        }
        .pixelCodePlate(insets: EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 0))
    }
}

private struct InstallCommandCard: View {
    let title: String
    let command: String

    @Environment(\.mobaideColors) private var colors

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .sectionHeading()
            HStack(alignment: .center, spacing: 8) {
                ScrollView(.horizontal, showsIndicators: false) {
                    Text(command)
                        .font(MobaideTypography.code)
                        .foregroundStyle(colors.text)
                        .lineLimit(1)
                        .textSelection(.enabled)
                }
                Spacer(minLength: 0)
                ShareLink(item: command) {
                    Image(systemName: "square.and.arrow.up")
                        .font(.system(size: 16))
                        .foregroundStyle(colors.accent)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("Share \(title) install command")
            }
        }
        .pixelCodePlate(insets: EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 0))
    }
}
