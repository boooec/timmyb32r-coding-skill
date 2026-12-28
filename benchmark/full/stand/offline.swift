import Darwin
import Foundation
import Virtualization

final class Boot: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ virtualMachine: VZVirtualMachine) {
        exit(0)
    }

    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        stop(error)
    }
}

func stop(_ error: Error) -> Never {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(2)
}

func disk(_ path: String, readOnly: Bool) throws -> VZVirtioBlockDeviceConfiguration {
    let device = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: path), readOnly: readOnly)
    return VZVirtioBlockDeviceConfiguration(attachment: device)
}

func configuration(_ arguments: [String]) throws -> VZVirtualMachineConfiguration {
    let config = VZVirtualMachineConfiguration()
    config.cpuCount = 4
    config.memorySize = 6 * 1024 * 1024 * 1024
    config.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
    let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
    serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: nil, fileHandleForWriting: .standardOutput)
    config.serialPorts = [serial]
    let boot = VZLinuxBootLoader(kernelURL: URL(fileURLWithPath: arguments[1]))
    boot.commandLine = "console=hvc0 root=/dev/vda rootfstype=ext4 rootflags=rw modules=virtio_blk init=/init"
    if arguments[2] != "-" {
        boot.initialRamdiskURL = URL(fileURLWithPath: arguments[2])
    }
    config.bootLoader = boot
    if arguments.count >= 4 {
        config.storageDevices = [try disk(arguments[3], readOnly: false)]
    }
    if arguments.count == 5 {
        config.storageDevices.append(try disk(arguments[4], readOnly: true))
    }
    try config.validate()
    return config
}

let arguments = CommandLine.arguments
guard (3...5).contains(arguments.count) else { exit(64) }
do {
    let config = try configuration(arguments)
    if arguments.count == 3 {
        print("validated")
        exit(0)
    }
    let vm = VZVirtualMachine(configuration: config)
    let delegate = Boot()
    vm.delegate = delegate
    vm.start { result in
        if case .failure(let issue) = result { stop(issue) }
    }
    withExtendedLifetime((vm, delegate)) { dispatchMain() }
} catch {
    stop(error)
}
