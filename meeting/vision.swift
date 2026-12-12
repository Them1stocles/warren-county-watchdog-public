// Local macOS fallback for the collector's single, size-limited PNG.
import Foundation
import Vision
guard CommandLine.arguments.count == 2 else { exit(2) }
let url = URL(fileURLWithPath: CommandLine.arguments[1])
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["en-US"]
request.usesLanguageCorrection = false
do {
    try VNImageRequestHandler(url: url, options: [:]).perform([request])
    let rows = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
    guard !rows.isEmpty else { exit(3) }
    print(rows.joined(separator: "\n"))
} catch {
    exit(4)
}
