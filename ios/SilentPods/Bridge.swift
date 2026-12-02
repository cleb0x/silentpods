import Foundation
import CoreMotion
import Network
import UIKit

/// Reads AirPods motion and streams it to the SilentPods program on the PC over UDP.
///
/// Phone -> PC packets (one JSON object per UDP datagram):
///   {"type":"hello","device":"iPhone","airpods":true}                  every second
///   {"type":"m","t":..,"acc":[x,y,z],"rot":[x,y,z],"att":[p,r,y],"q":[x,y,z,w],"loc":"left"}   every sample
///   {"type":"hold","down":true|false}                                   the big button
/// PC -> phone:
///   {"type":"status","pc":"NAME","prompt":"...","last":"word","lastOk":true,"capturing":false}
final class Bridge: NSObject, ObservableObject, CMHeadphoneMotionManagerDelegate {
    static let serviceType = "_silentpods._udp"
    static let defaultPort: UInt16 = 47800

    // UI state (main thread only)
    @Published var airpodsStreaming = false
    @Published var motionProblem: String? = nil
    @Published var rate = 0
    @Published var sensorBud = ""  // "left" / "right": which AirPod sends the motion
    @Published var pcName: String? = nil
    @Published var searchText = "Looking for your PC…"
    @Published var prompt = ""
    @Published var lastWord = ""
    @Published var lastWordOK = true
    @Published var pcCapturing = false
    @Published var holding = false
    @Published var manualHost: String = UserDefaults.standard.string(forKey: "manualHost") ?? ""

    private let motion = CMHeadphoneMotionManager()
    private let netQueue = DispatchQueue(label: "silentpods.net")
    private lazy var motionQueue: OperationQueue = {
        let q = OperationQueue()
        q.maxConcurrentOperationCount = 1
        q.underlyingQueue = netQueue
        return q
    }()

    // Network state (netQueue only)
    private var browser: NWBrowser?
    private var connection: NWConnection?
    private var connectedEndpoint: NWEndpoint?
    private var samplesThisSecond = 0
    private var lastSampleAt = Date.distantPast
    private var lastReplyAt = Date.distantPast
    private var lastLoc = ""

    private let deviceName = UIDevice.current.name
    private var started = false
    private var timer: Timer?

    // MARK: - Lifecycle

    func start() {
        guard !started else { return }
        started = true
        startMotion()
        reconnect()
        timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in self?.tick() }
    }

    private func startMotion() {
        motion.delegate = self
        guard motion.isDeviceMotionAvailable else {
            motionProblem = "This iPhone can't read headphone motion (needs iOS 14 or newer)."
            return
        }
        if CMHeadphoneMotionManager.authorizationStatus() == .denied {
            motionProblem = "Motion access is off. Turn it on in Settings › Privacy & Security › Motion & Fitness."
        }
        motion.startDeviceMotionUpdates(to: motionQueue) { [weak self] m, _ in
            guard let self = self, let m = m else { return }
            self.samplesThisSecond += 1
            self.lastSampleAt = Date()
            let a = m.userAcceleration, r = m.rotationRate, att = m.attitude, q = m.attitude.quaternion
            var loc = ""
            switch m.sensorLocation {
            case .headphoneLeft: loc = "left"
            case .headphoneRight: loc = "right"
            default: loc = ""
            }
            if loc != self.lastLoc {
                self.lastLoc = loc
                DispatchQueue.main.async { self.sensorBud = loc }
            }
            let packet: [String: Any] = [
                "type": "m",
                "t": m.timestamp,
                "acc": [a.x, a.y, a.z],
                "rot": [r.x, r.y, r.z],
                "att": [att.pitch, att.roll, att.yaw],
                "q": [q.x, q.y, q.z, q.w],
                "loc": loc,
            ]
            self.send(packet)
        }
    }

    /// Runs every second on the main thread: hello packet, rate, connection health.
    private func tick() {
        netQueue.async {
            let count = self.samplesThisSecond
            self.samplesThisSecond = 0
            let streaming = Date().timeIntervalSince(self.lastSampleAt) < 1.5
            let pcAlive = Date().timeIntervalSince(self.lastReplyAt) < 3.5
            self.send(["type": "hello", "device": self.deviceName, "airpods": streaming])
            DispatchQueue.main.async {
                self.rate = count
                self.airpodsStreaming = streaming
                if streaming { self.motionProblem = nil }
                if !pcAlive { self.pcName = nil }
            }
        }
    }

    // MARK: - Finding the PC

    func reconnect() {
        let host = manualHost.trimmingCharacters(in: .whitespacesAndNewlines)
        UserDefaults.standard.set(host, forKey: "manualHost")
        netQueue.async {
            self.browser?.cancel()
            self.browser = nil
            if host.isEmpty {
                self.startBrowsing()
            } else if let endpoint = Bridge.endpoint(fromManual: host) {
                self.connect(to: endpoint)
                DispatchQueue.main.async { self.searchText = "Connecting to \(host)…" }
            } else {
                DispatchQueue.main.async { self.searchText = "That address doesn't look right. Example: 192.168.1.20" }
            }
        }
    }

    func useAutomatic() {
        manualHost = ""
        reconnect()
    }

    /// silentpods://connect?host=192.168.1.20&port=47800 (from the QR code on the PC).
    func handle(url: URL) {
        guard url.scheme == "silentpods",
              let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let host = comps.queryItems?.first(where: { $0.name == "host" })?.value else { return }
        let port = comps.queryItems?.first(where: { $0.name == "port" })?.value
        manualHost = port.map { "\(host):\($0)" } ?? host
        reconnect()
    }

    private static func endpoint(fromManual text: String) -> NWEndpoint? {
        var host = text
        var port = defaultPort
        if let colon = text.lastIndex(of: ":"), !text.contains("]") {
            host = String(text[..<colon])
            guard let p = UInt16(text[text.index(after: colon)...]) else { return nil }
            port = p
        }
        guard !host.isEmpty, let nwPort = NWEndpoint.Port(rawValue: port) else { return nil }
        return .hostPort(host: NWEndpoint.Host(host), port: nwPort)
    }

    private func startBrowsing() {
        let params = NWParameters.udp
        params.includePeerToPeer = false
        let b = NWBrowser(for: .bonjour(type: Bridge.serviceType, domain: nil), using: params)
        b.browseResultsChangedHandler = { [weak self] results, _ in
            guard let self = self, let first = results.first else { return }
            if self.connectedEndpoint != first.endpoint {
                self.connect(to: first.endpoint)
            }
        }
        b.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed(let error):
                DispatchQueue.main.async {
                    self?.searchText = "Can't search the network (\(error.localizedDescription)). Allow Local Network for SilentPods in Settings, or scan the QR code on the PC."
                }
            case .waiting:
                DispatchQueue.main.async {
                    self?.searchText = "Waiting for Wi-Fi. Allow Local Network for SilentPods in Settings › Privacy & Security › Local Network."
                }
            default:
                break
            }
        }
        browser = b
        b.start(queue: netQueue)
        DispatchQueue.main.async { self.searchText = "Looking for your PC… Start SilentPods on the PC, same Wi-Fi." }
    }

    private func connect(to endpoint: NWEndpoint) {
        connection?.cancel()
        let c = NWConnection(to: endpoint, using: .udp)
        connection = c
        connectedEndpoint = endpoint
        c.stateUpdateHandler = { [weak self] state in
            if case .failed = state {
                DispatchQueue.main.asyncAfter(deadline: .now() + 2) { self?.reconnect() }
            }
        }
        c.start(queue: netQueue)
        receive(on: c)
        send(["type": "hello", "device": self.deviceName, "airpods": false])
    }

    private func receive(on c: NWConnection) {
        c.receiveMessage { [weak self] data, _, _, error in
            guard let self = self else { return }
            if let data = data, let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                self.lastReplyAt = Date()
                DispatchQueue.main.async { self.apply(status: obj) }
            }
            if error == nil, c === self.connection {
                self.receive(on: c)
            }
        }
    }

    private func apply(status: [String: Any]) {
        guard status["type"] as? String == "status" else { return }
        pcName = status["pc"] as? String ?? "PC"
        prompt = status["prompt"] as? String ?? ""
        lastWord = status["last"] as? String ?? ""
        lastWordOK = status["lastOk"] as? Bool ?? true
        pcCapturing = status["capturing"] as? Bool ?? false
    }

    // MARK: - Sending

    /// Call on netQueue.
    private func send(_ packet: [String: Any]) {
        guard let c = connection, let data = try? JSONSerialization.data(withJSONObject: packet) else { return }
        c.send(content: data, completion: .idempotent)
    }

    func setHolding(_ down: Bool) {
        guard holding != down else { return }
        holding = down
        UIImpactFeedbackGenerator(style: down ? .medium : .light).impactOccurred()
        netQueue.async { self.send(["type": "hold", "down": down]) }
    }

    // MARK: - CMHeadphoneMotionManagerDelegate

    func headphoneMotionManagerDidConnect(_ manager: CMHeadphoneMotionManager) {
        DispatchQueue.main.async { self.motionProblem = nil }
    }

    func headphoneMotionManagerDidDisconnect(_ manager: CMHeadphoneMotionManager) {
        DispatchQueue.main.async { self.airpodsStreaming = false }
    }
}
