import CoreImage
import CoreImage.CIFilterBuiltins
import SwiftUI

/// A QR code of a text, drawn black on white with its quiet zone, without
/// smoothing. Made on the device: the text never leaves it.
struct QrCodeImage: View {
    let text: String
    var label = "QR code"

    var body: some View {
        if let image = Self.render(text) {
            Image(decorative: image, scale: 1)
                .interpolation(.none)
                .resizable()
                .aspectRatio(1, contentMode: .fit)
                .accessibilityLabel(label)
        } else {
            Image(systemName: "qrcode")
                .resizable()
                .aspectRatio(1, contentMode: .fit)
                .foregroundStyle(.secondary)
                .accessibilityLabel(label)
        }
    }

    static func render(_ text: String) -> CGImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(text.utf8)
        filter.correctionLevel = "M"
        guard let output = filter.outputImage else { return nil }
        let scale: CGFloat = 8
        let scaled = output.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        // Four modules of white quiet zone on each side.
        let framed = scaled.extent.insetBy(dx: -4 * scale, dy: -4 * scale)
        let image = scaled.composited(over: CIImage(color: .white).cropped(to: framed))
        return CIContext(options: [.useSoftwareRenderer: true]).createCGImage(image, from: framed)
    }
}
