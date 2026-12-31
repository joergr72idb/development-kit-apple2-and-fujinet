/* a2state - freeze and restore for a2ctl: AppleWin's own save state, which is part of the core library but
 * not of FujiNet Go's session API. The emulator is not changed. Only while its thread is parked. */
#include <exception>
#include <string>

void Snapshot_SetFilename(const std::string &filename, const std::string &path);    /* AppleWin, SaveState.h */
void Snapshot_SaveState(void);
void Snapshot_LoadState(void);

/* path: absolute. AppleWin reports its errors in the log only: the caller looks at the file (save) or at the
 * registers (load). */
extern "C" int a2state(int save, const char *path)
{
    try {
        const std::string p(path);
        const size_t i = p.rfind('/');
        if (i == std::string::npos)
            return -1;
        Snapshot_SetFilename(p.substr(i + 1), p.substr(0, i + 1));
        if (save) Snapshot_SaveState(); else Snapshot_LoadState();
        return 0;
    } catch (const std::exception &) {
        return -1;
    }
}
