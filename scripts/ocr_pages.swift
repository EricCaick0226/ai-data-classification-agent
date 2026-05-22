import AppKit
import Foundation
import Vision

struct PageOCR {
    let path: URL
    let text: String
}

func usage() {
    print("Usage: swift scripts/ocr_pages.swift <image_dir_or_file> <output_dir>")
}

func pageNumber(_ url: URL) -> Int {
    let name = url.deletingPathExtension().lastPathComponent
    let pattern = #"page_(\d+)"#
    guard let regex = try? NSRegularExpression(pattern: pattern),
          let match = regex.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)),
          let range = Range(match.range(at: 1), in: name) else {
        return Int.max
    }
    return Int(name[range]) ?? Int.max
}

func imageFiles(from input: URL) -> [URL] {
    var isDirectory: ObjCBool = false
    guard FileManager.default.fileExists(atPath: input.path, isDirectory: &isDirectory) else {
        return []
    }

    if !isDirectory.boolValue {
        return [input]
    }

    let files = (try? FileManager.default.contentsOfDirectory(
        at: input,
        includingPropertiesForKeys: nil
    )) ?? []

    return files
        .filter { ["png", "jpg", "jpeg", "tif", "tiff"].contains($0.pathExtension.lowercased()) }
        .sorted {
            let left = pageNumber($0)
            let right = pageNumber($1)
            if left != right { return left < right }
            return $0.lastPathComponent < $1.lastPathComponent
        }
}

func cgImage(from url: URL) -> CGImage? {
    guard let image = NSImage(contentsOf: url) else {
        return nil
    }

    var rect = NSRect(origin: .zero, size: image.size)
    return image.cgImage(forProposedRect: &rect, context: nil, hints: nil)
}

func recognizeText(in imageURL: URL) throws -> String {
    guard let image = cgImage(from: imageURL) else {
        return ""
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.minimumTextHeight = 0.006

    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    try handler.perform([request])

    let observations = request.results ?? []
    let lines = observations.compactMap { observation in
        observation.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    return lines.filter { !$0.isEmpty }.joined(separator: "\n")
}

let args = CommandLine.arguments
guard args.count == 3 else {
    usage()
    exit(2)
}

let inputURL = URL(fileURLWithPath: args[1])
let outputURL = URL(fileURLWithPath: args[2])
try FileManager.default.createDirectory(at: outputURL, withIntermediateDirectories: true)

let files = imageFiles(from: inputURL)
guard !files.isEmpty else {
    fputs("No image files found: \(inputURL.path)\n", stderr)
    exit(1)
}

var combinedBlocks: [String] = []
for file in files {
    let text = try recognizeText(in: file)
    let outputName = file.deletingPathExtension().lastPathComponent + ".txt"
    let pageOutputURL = outputURL.appendingPathComponent(outputName)
    try text.write(to: pageOutputURL, atomically: true, encoding: .utf8)

    let header = "===== \(file.lastPathComponent) ====="
    combinedBlocks.append(header + "\n" + text)
    print("OCR \(file.lastPathComponent): \(text.count) chars")
}

let combined = combinedBlocks.joined(separator: "\n\n")
try combined.write(
    to: outputURL.appendingPathComponent("combined.txt"),
    atomically: true,
    encoding: .utf8
)
