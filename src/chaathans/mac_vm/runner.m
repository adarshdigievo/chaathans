// One Linux VM for as long as its Chaathans parent holds stdin open.
#import <Foundation/Foundation.h>
#import <Virtualization/Virtualization.h>
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

static VZVirtualMachine *machine;
static dispatch_source_t listener, owner;

static void fail(NSString *message) {
    fprintf(stderr, "%s\n", message.UTF8String);
    exit(EXIT_FAILURE);
}

@interface Lifecycle : NSObject <VZVirtualMachineDelegate>
@end
@implementation Lifecycle
- (void)guestDidStopVirtualMachine:(VZVirtualMachine *)vm { exit(EXIT_SUCCESS); }
- (void)virtualMachine:(VZVirtualMachine *)vm didStopWithError:(NSError *)error {
    fail(error.localizedDescription);
}
@end
static Lifecycle *lifecycle;

// SSH uses a separate virtio connection for each stream. The VM needs no IP
// address. Preserve half-closes so the last bytes of an ACP response survive EOF.
static void copyStream(int from, int to) {
    char buf[32768];
    for (;;) {
        ssize_t n = read(from, buf, sizeof buf);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        ssize_t sent = 0;
        while (sent < n) {
            ssize_t wrote = write(to, buf + sent, n - sent);
            if (wrote < 0 && errno == EINTR) continue;
            if (wrote <= 0) goto done;
            sent += wrote;
        }
    }
done:
    shutdown(to, SHUT_WR);
}

static void bridge(int client) {
    VZVirtioSocketDevice *device = (VZVirtioSocketDevice *)machine.socketDevices.firstObject;
    [device connectToPort:22 completionHandler:^(VZVirtioSocketConnection *link, NSError *error) {
        if (!link) { close(client); return; }
        int guest = link.fileDescriptor;
        int flags = fcntl(guest, F_GETFL);
        if (flags < 0 || fcntl(guest, F_SETFL, flags & ~O_NONBLOCK) < 0) {
            close(client); return;
        }
        dispatch_queue_t queue = dispatch_get_global_queue(QOS_CLASS_UTILITY, 0);
        dispatch_group_t pair = dispatch_group_create();
        dispatch_group_async(pair, queue, ^{ copyStream(client, guest); });
        dispatch_group_async(pair, queue, ^{ copyStream(guest, client); });
        dispatch_group_notify(pair, dispatch_get_main_queue(), ^{ close(client); [link close]; });
    }];
}

static void listenForSSH(void) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in addr = {.sin_len = sizeof addr, .sin_family = AF_INET,
                               .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    socklen_t len = sizeof addr;
    if (fd < 0 || bind(fd, (void *)&addr, len) || listen(fd, 16) || getsockname(fd, (void *)&addr, &len))
        fail(@"Could not open the private VM connection.");
    listener = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, fd, 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(listener, ^{
        int client = accept(fd, NULL, NULL);
        if (client >= 0) bridge(client);
    });
    dispatch_resume(listener);
    printf("%u\n", (unsigned)ntohs(addr.sin_port));
    fflush(stdout);
}

static NSURL *url(const char *path) {
    return [NSURL fileURLWithFileSystemRepresentation:path isDirectory:NO relativeToURL:nil];
}
static VZVirtioBlockDeviceConfiguration *drive(NSURL *path, BOOL readOnly) {
    NSError *error = nil;
    VZDiskImageStorageDeviceAttachment *disk =
        [[VZDiskImageStorageDeviceAttachment alloc] initWithURL:path readOnly:readOnly
             cachingMode:VZDiskImageCachingModeCached synchronizationMode:VZDiskImageSynchronizationModeFsync error:&error];
    if (!disk) fail(error.localizedDescription);
    return [[VZVirtioBlockDeviceConfiguration alloc] initWithAttachment:disk];
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (!VZVirtualMachine.supported) fail(@"Apple virtualization is unavailable on this Mac.");
        if (argc == 2 && strcmp(argv[1], "check") == 0) return 0;
        if (argc != 3 && argc != 4) fail(@"Usage: chaathans-vm disk efi [setup-seed]");
        signal(SIGPIPE, SIG_IGN);
        NSError *error = nil;
        NSURL *efi = url(argv[2]);
        VZEFIBootLoader *boot = [[VZEFIBootLoader alloc] init];
        boot.variableStore = [[NSFileManager defaultManager] fileExistsAtPath:efi.path] ?
            [[VZEFIVariableStore alloc] initWithURL:efi] :
            [[VZEFIVariableStore alloc] initCreatingVariableStoreAtURL:efi options:0 error:&error];
        if (!boot.variableStore) fail(error.localizedDescription);
        VZVirtualMachineConfiguration *config = [[VZVirtualMachineConfiguration alloc] init];
        config.bootLoader = boot;
        config.CPUCount = MIN(2, VZVirtualMachineConfiguration.maximumAllowedCPUCount);
        config.memorySize = 3ULL * 1024 * 1024 * 1024;
        config.entropyDevices = @[[[VZVirtioEntropyDeviceConfiguration alloc] init]];
        config.socketDevices = @[[[VZVirtioSocketDeviceConfiguration alloc] init]];
        NSMutableArray *disks = [NSMutableArray arrayWithObject:drive(url(argv[1]), NO)];
        if (argc == 4) {
            // Only the first-boot installer has a network card or a seed disk.
            [disks addObject:drive(url(argv[3]), YES)];
            VZVirtioNetworkDeviceConfiguration *net = [[VZVirtioNetworkDeviceConfiguration alloc] init];
            net.attachment = [[VZNATNetworkDeviceAttachment alloc] init];
            config.networkDevices = @[net];
            VZVirtioConsoleDeviceSerialPortConfiguration *console = [[VZVirtioConsoleDeviceSerialPortConfiguration alloc] init];
            console.attachment = [[VZFileHandleSerialPortAttachment alloc] initWithFileHandleForReading:nil
                                                  fileHandleForWriting:NSFileHandle.fileHandleWithStandardError];
            config.serialPorts = @[console];
        }
        config.storageDevices = disks;
        if (![config validateWithError:&error]) fail(error.localizedDescription);
        machine = [[VZVirtualMachine alloc] initWithConfiguration:config queue:dispatch_get_main_queue()];
        lifecycle = [Lifecycle new];
        machine.delegate = lifecycle;
        owner = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, STDIN_FILENO, 0, dispatch_get_main_queue());
        dispatch_source_set_event_handler(owner, ^{ exit(EXIT_SUCCESS); });
        dispatch_resume(owner);
        dispatch_async(dispatch_get_main_queue(), ^{
            [machine startWithCompletionHandler:^(NSError *startError) {
                if (startError) fail(startError.localizedDescription);
                listenForSSH();
            }];
        });
        dispatch_main();
    }
}
