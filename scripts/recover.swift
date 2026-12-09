// recover — 给已出好的成片换封面（片头那几帧），时长、音频、正片画面不变。
//
// 用法：recover <旧成片.mp4> <新封面.png> <输出.mp4> [--frames N] [--bitrate 7000000]
//
// 旧成片的封面是片头的静止几帧（实测 1599、1706 期都是 3 帧 = 0.1 秒），音频从 0 秒开始。
// 默认自动探测封面帧数：逐帧与第 1 帧比较，直到画面突变；探测不到 1–15 帧之间的结果就报错退出，
// 防止把没有封面的片子的正片开头盖掉。
// 视频重新编码（H.264 High，默认 7 Mbps，与人工剪映导出的码率一致），音频原样拷贝不重编。
import Foundation
import AVFoundation
import CoreImage
import AppKit

func die(_ m: String) -> Never { FileHandle.standardError.write(("✗ " + m + "\n").data(using: .utf8)!); exit(1) }

// recover frame <in.mp4> <秒> <out.png>：抽一帧（核对用），免得每次抽帧都要现编译 swift 脚本
if CommandLine.arguments.count == 5 && CommandLine.arguments[1] == "frame" {
    let a = CommandLine.arguments
    let g = AVAssetImageGenerator(asset: AVURLAsset(url: URL(fileURLWithPath: a[2])))
    g.appliesPreferredTrackTransform = true
    g.requestedTimeToleranceBefore = .zero; g.requestedTimeToleranceAfter = .zero
    g.maximumSize = CGSize(width: 960, height: 960)
    guard let cg = try? g.copyCGImage(at: CMTime(seconds: Double(a[3])!, preferredTimescale: 600), actualTime: nil),
          let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:]) else {
        die("抽帧失败（在 Codex 等沙盒里运行时，系统视频解码可能被拦截，需在沙盒外运行）")
    }
    try! png.write(to: URL(fileURLWithPath: a[4]))
    exit(0)
}

var pos: [String] = []
var forcedFrames: Int? = nil
var bitrate = 7_000_000
do {
    var i = 1
    let a = CommandLine.arguments
    while i < a.count {
        switch a[i] {
        case "--frames": forcedFrames = Int(a[i+1]); i += 2
        case "--bitrate": bitrate = Int(a[i+1])!; i += 2
        default: pos.append(a[i]); i += 1
        }
    }
}
guard pos.count == 3 else { die("usage: recover <in.mp4> <cover.png> <out.mp4> [--frames N] [--bitrate B]") }
let inURL = URL(fileURLWithPath: pos[0]), coverPath = pos[1], outPath = pos[2]

let asset = AVURLAsset(url: inURL)
guard let vTrack = asset.tracks(withMediaType: .video).first else { die("没有视频轨") }
let aTrack = asset.tracks(withMediaType: .audio).first
let size = vTrack.naturalSize.applying(vTrack.preferredTransform)
let W = Int(abs(size.width).rounded()), H = Int(abs(size.height).rounded())
let fps = Double(vTrack.nominalFrameRate)

// ---------- 封面图 ----------
guard let ni = NSImage(contentsOfFile: coverPath),
      let coverImg = ni.cgImage(forProposedRect: nil, context: nil, hints: nil) else { die("读不了封面图 \(coverPath)") }
let cr = Double(coverImg.width) / Double(coverImg.height), vr = Double(W) / Double(H)
if abs(cr - vr) / vr > 0.02 { die("封面比例 \(coverImg.width)×\(coverImg.height) 和视频 \(W)×\(H) 不一致（横竖版放反了？）") }

let dev = CGColorSpaceCreateDeviceRGB()
let bmpInfo = CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue

// 缩到 64×64 灰度，用来比较两帧是否相同
func thumb(_ pb: CVPixelBuffer) -> [Double] {
    CVPixelBufferLockBaseAddress(pb, .readOnly); defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
    let w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb), bpr = CVPixelBufferGetBytesPerRow(pb)
    let p = CVPixelBufferGetBaseAddress(pb)!.assumingMemoryBound(to: UInt8.self)
    var out = [Double](repeating: 0, count: 64*64)
    for y in 0..<64 { for x in 0..<64 {
        let o = (y * h / 64) * bpr + (x * w / 64) * 4
        out[y*64+x] = 0.114*Double(p[o]) + 0.587*Double(p[o+1]) + 0.299*Double(p[o+2])
    } }
    return out
}
func diff(_ a: [Double], _ b: [Double]) -> Double { zip(a, b).map { abs($0 - $1) }.reduce(0, +) / Double(a.count) }

let readSettings: [String: Any] = [kCVPixelBufferPixelFormatTypeKey as String: Int(kCVPixelFormatType_32BGRA)]

// ---------- 1. 探测封面帧数 ----------
var coverFrames: Int
if let f = forcedFrames { coverFrames = f } else {
    let r = try! AVAssetReader(asset: asset)
    let o = AVAssetReaderTrackOutput(track: vTrack, outputSettings: readSettings)
    r.add(o); r.startReading()
    var first: [Double]? = nil, n = 0, found: Int? = nil
    while n < 31, let sb = o.copyNextSampleBuffer() {
        guard let pb = CMSampleBufferGetImageBuffer(sb) else { continue }
        let t = thumb(pb)
        if first == nil { first = t } else if diff(first!, t) > 12 { found = n; break }
        n += 1
    }
    if r.status == .failed || n == 0 {
        die("读不出视频画面：\(r.error?.localizedDescription ?? "解码器没返回任何帧")。在 Codex 等沙盒里运行时，系统视频解码会被拦截，需在沙盒外运行")
    }
    r.cancelReading()
    guard let f = found, (1...15).contains(f) else {
        die("没探测到片头封面（前 30 帧里没有画面突变点，或静止超过 15 帧）。确认这条有封面后可用 --frames N 指定")
    }
    coverFrames = f
}
print("视频 \(W)×\(H) \(fps)fps 时长 \(String(format: "%.2f", CMTimeGetSeconds(asset.duration)))s；片头封面 \(coverFrames) 帧")

// ---------- 2. 读写 ----------
let reader = try! AVAssetReader(asset: asset)
let vOut = AVAssetReaderTrackOutput(track: vTrack, outputSettings: readSettings)
vOut.alwaysCopiesSampleData = false
reader.add(vOut)
var aOut: AVAssetReaderTrackOutput? = nil
if let at = aTrack { let o = AVAssetReaderTrackOutput(track: at, outputSettings: nil); reader.add(o); aOut = o }

try? FileManager.default.removeItem(atPath: outPath)
let writer = try! AVAssetWriter(outputURL: URL(fileURLWithPath: outPath), fileType: .mp4)
writer.shouldOptimizeForNetworkUse = true
let vIn = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264,
    AVVideoWidthKey: W, AVVideoHeightKey: H,
    AVVideoCompressionPropertiesKey: [
        AVVideoAverageBitRateKey: bitrate,
        AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
        AVVideoMaxKeyFrameIntervalKey: Int(fps*2),
        AVVideoAllowFrameReorderingKey: true,
    ],
])
vIn.expectsMediaDataInRealTime = false
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: vIn, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: Int(kCVPixelFormatType_32BGRA),
    kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H,
])
writer.add(vIn)
var aIn: AVAssetWriterInput? = nil
if let at = aTrack {
    let hint = at.formatDescriptions.first as! CMFormatDescription
    let i = AVAssetWriterInput(mediaType: .audio, outputSettings: nil, sourceFormatHint: hint)
    i.expectsMediaDataInRealTime = false
    writer.add(i); aIn = i
}

reader.startReading()
writer.startWriting()
writer.startSession(atSourceTime: .zero)

var coverBuf: CVPixelBuffer? = nil
func makeCoverBuffer() -> CVPixelBuffer {
    var pb: CVPixelBuffer?
    CVPixelBufferPoolCreatePixelBuffer(nil, adaptor.pixelBufferPool!, &pb)
    CVPixelBufferLockBaseAddress(pb!, [])
    let c = CGContext(data: CVPixelBufferGetBaseAddress(pb!), width: W, height: H, bitsPerComponent: 8,
                      bytesPerRow: CVPixelBufferGetBytesPerRow(pb!), space: dev, bitmapInfo: bmpInfo)!
    c.interpolationQuality = .high
    c.draw(coverImg, in: CGRect(x: 0, y: 0, width: W, height: H))
    CVPixelBufferUnlockBaseAddress(pb!, [])
    return pb!
}

let group = DispatchGroup()
var vFrames = 0
group.enter()
vIn.requestMediaDataWhenReady(on: DispatchQueue(label: "v")) {
    while vIn.isReadyForMoreMediaData {
        guard let sb = vOut.copyNextSampleBuffer() else { vIn.markAsFinished(); group.leave(); return }
        guard let src = CMSampleBufferGetImageBuffer(sb) else { continue }
        let pts = CMSampleBufferGetPresentationTimeStamp(sb)
        var buf = src
        if vFrames < coverFrames {
            if coverBuf == nil { coverBuf = makeCoverBuffer() }
            buf = coverBuf!
        }
        if !adaptor.append(buf, withPresentationTime: pts) { die("写视频帧失败: \(String(describing: writer.error))") }
        vFrames += 1
        if vFrames % 1800 == 0 { FileHandle.standardError.write("  \(vFrames) 帧\n".data(using: .utf8)!) }
    }
}
if let ai = aIn, let ao = aOut {
    group.enter()
    ai.requestMediaDataWhenReady(on: DispatchQueue(label: "a")) {
        while ai.isReadyForMoreMediaData {
            guard let sb = ao.copyNextSampleBuffer() else { ai.markAsFinished(); group.leave(); return }
            ai.append(sb)
        }
    }
}
group.wait()
let sem = DispatchSemaphore(value: 0)
writer.finishWriting { sem.signal() }
sem.wait()
if writer.status != .completed { die("写文件失败: \(String(describing: writer.error))") }

// ---------- 3. 自检 ----------
let outAsset = AVURLAsset(url: URL(fileURLWithPath: outPath))
let dIn = CMTimeGetSeconds(asset.duration), dOut = CMTimeGetSeconds(outAsset.duration)
print("写出 \(outPath)：\(vFrames) 帧，时长 \(String(format: "%.3f", dOut))s（原 \(String(format: "%.3f", dIn))s）")
if abs(dIn - dOut) > 0.05 { die("时长变了 \(dIn) → \(dOut)") }
