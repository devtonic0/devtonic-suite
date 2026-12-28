/* stdin pins the installed Info.plist from before the shell's version check.
 * Serialize competing installers on that inode and reject a superseded bundle. */
#include <fcntl.h>
#include <stdio.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

int main(int argc, char **argv) {
    struct stat pinned, live, staged;
    if (argc != 3 || fstat(STDIN_FILENO, &pinned) || !S_ISREG(pinned.st_mode) ||
        flock(STDIN_FILENO, LOCK_EX | LOCK_NB)) return 1;
    int app = open(argv[1], O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
    if (app < 0 || fstatat(app, "Contents/Info.plist", &live, AT_SYMLINK_NOFOLLOW) ||
        live.st_dev != pinned.st_dev || live.st_ino != pinned.st_ino ||
        lstat(argv[2], &staged) || !S_ISDIR(staged.st_mode)) return 1;
    return renamex_np(argv[1], argv[2], RENAME_SWAP) == 0 ? 0 : 1;
}
