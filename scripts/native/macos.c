/* Finder entry point. Replace this process with the relocated Tk application. */
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(void) {
    char path[PATH_MAX], resolved[PATH_MAX];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path, &size) || !realpath(path, resolved)) return 1;
    char *name = strrchr(resolved, '/');
    if (!name) return 1;
    *name = '\0';
    if (chdir(resolved) || chdir("../Resources")) return 1;
    const char *python = "./python/bin/python3.14";
    execl(python, python, "-I", "-B", "launch.py", (char *)NULL);
    return 1;
}
