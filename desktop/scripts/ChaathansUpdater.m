// Chaathans performs discovery, obtains consent, drains work and backs up
// before launching this one-shot Sparkle driver. Only update our own parent.
#import <AppKit/AppKit.h>
#import <Sparkle/Sparkle.h>
#import <unistd.h>

@interface UpdateDriver : NSObject <SPUUserDriver, SPUUpdaterDelegate>
@property (nonatomic, copy) NSString *feed;
@property (nonatomic, copy) NSString *version;
@property (nonatomic) BOOL relaunched;
@end

@implementation UpdateDriver
- (NSString *)feedURLStringForUpdater:(SPUUpdater *)updater { return self.feed; }
- (void)showUpdateFoundWithAppcastItem:(SUAppcastItem *)item state:(SPUUserUpdateState *)state
                                  reply:(void (^)(SPUUserUpdateChoice))reply {
    // Never resume a previously cached or different release under this click.
    NSURL *zip = [[[NSURL URLWithString:self.feed] URLByDeletingLastPathComponent] URLByAppendingPathComponent:@"update.zip"];
    if (!state.userInitiated || state.stage != SPUUserUpdateStageNotDownloaded ||
        ![item.versionString isEqualToString:self.version] || ![item.fileURL isEqual:zip]) {
        // Let Sparkle discard any cached download and finish its cycle.
        // The completion delegate reports failure without a relaunch.
        reply(SPUUserUpdateChoiceSkip);
        return;
    }
    reply(SPUUserUpdateChoiceInstall);
}
- (void)showReadyToInstallAndRelaunch:(void (^)(SPUUserUpdateChoice))reply {
    // Sparkle has verified and staged the archive. If the parent failed to
    // save its state or disappeared, explicitly discard the staged update.
    puts("ready");
    fflush(stdout);
    char answer[16];
    if (!fgets(answer, sizeof answer, stdin) || strcmp(answer, "install\n")) {
        reply(SPUUserUpdateChoiceSkip);
        return;
    }
    reply(SPUUserUpdateChoiceInstall);
}
- (void)updater:(SPUUpdater *)updater didFinishUpdateCycleForUpdateCheck:(SPUUpdateCheck)check error:(NSError *)error {
    if (error) NSLog(@"Chaathans update failed: %@", error);
    exit(error || !self.relaunched ? 1 : 0);
}
- (void)showUpdatePermissionRequest:(SPUUpdatePermissionRequest *)request reply:(void (^)(SUUpdatePermissionResponse *))reply {
    reply([[SUUpdatePermissionResponse alloc] initWithAutomaticUpdateChecks:NO sendSystemProfile:NO]);
}
- (void)showUpdaterError:(NSError *)error acknowledgement:(void (^)(void))done { done(); }
- (void)showUpdateNotFoundWithError:(NSError *)error acknowledgement:(void (^)(void))done { done(); }
- (void)showUpdateInstalledAndRelaunched:(BOOL)relaunched acknowledgement:(void (^)(void))done {
    self.relaunched = relaunched;
    done();
}
// The existing Updates screen owns progress and errors.
- (void)showUserInitiatedUpdateCheckWithCancellation:(void (^)(void))cancel {}
- (void)showUpdateReleaseNotesWithDownloadData:(SPUDownloadData *)data {}
- (void)showUpdateReleaseNotesFailedToDownloadWithError:(NSError *)error {}
- (void)showDownloadInitiatedWithCancellation:(void (^)(void))cancel {}
- (void)showDownloadDidReceiveExpectedContentLength:(uint64_t)length {}
- (void)showDownloadDidReceiveDataOfLength:(uint64_t)length {}
- (void)showDownloadDidStartExtractingUpdate {}
- (void)showExtractionReceivedProgress:(double)progress {}
- (void)showInstallingUpdateWithApplicationTerminated:(BOOL)terminated retryTerminatingApplication:(void (^)(void))retry {}
- (void)dismissUpdateInstallation {}
@end

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc != 3) return 2;
        NSRunningApplication *parent = [NSRunningApplication runningApplicationWithProcessIdentifier:getppid()];
        NSURL *app = parent.bundleURL;
        NSURL *tool = [app URLByAppendingPathComponent:@"Contents/Helpers/ChaathansUpdater"];
        if (!app || ![tool.path.stringByResolvingSymlinksInPath isEqualToString:
                      NSProcessInfo.processInfo.arguments[0].stringByResolvingSymlinksInPath]) return 2;
        NSBundle *host = [NSBundle bundleWithURL:app];
        __attribute__((objc_precise_lifetime)) UpdateDriver *driver = [UpdateDriver new];
        driver.feed = NSProcessInfo.processInfo.arguments[1];
        driver.version = NSProcessInfo.processInfo.arguments[2];
        NSURL *url = [NSURL URLWithString:driver.feed];
        if (![url.scheme isEqual:@"http"] || ![url.host isEqual:@"127.0.0.1"] || !url.port ||
            ![host objectForInfoDictionaryKey:@"SUPublicEDKey"]) return 2;
        __attribute__((objc_precise_lifetime)) SPUUpdater *updater =
            [[SPUUpdater alloc] initWithHostBundle:host applicationBundle:host userDriver:driver delegate:driver];
        NSError *error = nil;
        if (![updater startUpdater:&error]) {
            NSLog(@"Unable to initialize Chaathans updates: %@", error);
            return 1;
        }
        [updater checkForUpdates];
        [[NSRunLoop currentRunLoop] run];
    }
    return 1;
}
