#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define SOCKET_TIMEOUT_MS 2000
#define REPLY_MAX 4096
#define OUTPUT_NAME_MAX 128

static char bin_dir[PATH_MAX];
static char runtime_dir[PATH_MAX];
static int tracing;

static double now_ms(clockid_t clock)
{
    struct timespec t;
    clock_gettime(clock, &t);
    return t.tv_sec * 1000.0 + t.tv_nsec / 1e6;
}

static void trace(const char *step, double since)
{
    if (tracing)
        fprintf(stderr, "lilypad-trace %.0f %s: %.2f ms\n", now_ms(CLOCK_REALTIME), step,
                now_ms(CLOCK_MONOTONIC) - since);
}

static uint32_t fnv1a32(const char *text)
{
    uint32_t hash = 0x811c9dc5;
    for (const unsigned char *byte = (const unsigned char *)text; *byte; byte++)
        hash = (hash ^ *byte) * 0x01000193;
    return hash;
}

static int unix_request(const char *path, const char *line, char *reply, size_t reply_size)
{
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (strlen(path) >= sizeof address.sun_path)
        return -1;
    strcpy(address.sun_path, path);
    int conn = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (conn < 0)
        return -1;
    struct timeval timeout = {SOCKET_TIMEOUT_MS / 1000, SOCKET_TIMEOUT_MS % 1000 * 1000};
    setsockopt(conn, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
    setsockopt(conn, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout);
    size_t length = strlen(line);
    size_t received = 0;
    if (connect(conn, (struct sockaddr *)&address, sizeof address) < 0 ||
        write(conn, line, length) != (ssize_t)length) {
        close(conn);
        return -1;
    }
    while (received + 1 < reply_size) {
        ssize_t got = read(conn, reply + received, reply_size - 1 - received);
        if (got <= 0)
            break;
        received += (size_t)got;
        if (memchr(reply + received - got, '\n', (size_t)got))
            break;
    }
    close(conn);
    reply[received] = '\0';
    char *newline = strchr(reply, '\n');
    if (!newline)
        return -1;
    *newline = '\0';
    return 0;
}

static int focused_output(char name[OUTPUT_NAME_MAX])
{
    const char *niri_socket = getenv("NIRI_SOCKET");
    char reply[REPLY_MAX];
    static const char prefix[] = "{\"Ok\":{\"FocusedOutput\":{\"name\":\"";
    if (!niri_socket || unix_request(niri_socket, "\"FocusedOutput\"\n", reply, sizeof reply) < 0 ||
        strncmp(reply, prefix, sizeof prefix - 1) != 0)
        return -1;
    const char *start = reply + sizeof prefix - 1;
    size_t length = strcspn(start, "\"\\");
    if (start[length] != '"' || length == 0 || length >= OUTPUT_NAME_MAX)
        return -1;
    memcpy(name, start, length);
    name[length] = '\0';
    return 0;
}

static void exec_cli(const char *command, const char *token, int lock_fd)
{
    char cli[PATH_MAX + 16];
    char lock_fd_text[16];
    snprintf(cli, sizeof cli, "%s/lilypad", bin_dir);
    snprintf(lock_fd_text, sizeof lock_fd_text, "%d", lock_fd);
    if (token)
        execl(cli, cli, command, "--await", token, lock_fd_text, (char *)NULL);
    else
        execl(cli, cli, command, (char *)NULL);
    perror(cli);
    exit(127);
}

int main(int argc, char **argv)
{
    double started = now_ms(CLOCK_MONOTONIC);
    tracing = getenv("LILYPAD_TRACE") && !strcmp(getenv("LILYPAD_TRACE"), "1");
    const char *command = argc > 1 ? argv[1] : "region";
    int recording_pick = !strcmp(command, "record");
    if (argc > 2 || (!recording_pick && strcmp(command, "region"))) {
        fprintf(stderr, "usage: lilypad-pick [region|record]\n");
        return 2;
    }

    char self[PATH_MAX];
    ssize_t self_length = readlink("/proc/self/exe", self, sizeof self - 1);
    if (self_length <= 0)
        return 1;
    self[self_length] = '\0';
    snprintf(bin_dir, sizeof bin_dir, "%s", dirname(self));
    char repo[PATH_MAX], shell_dir[PATH_MAX + 8];
    snprintf(repo, sizeof repo, "%s", bin_dir);
    snprintf(shell_dir, sizeof shell_dir, "%s/shell", dirname(repo));

    const char *xdg_runtime = getenv("XDG_RUNTIME_DIR");
    snprintf(runtime_dir, sizeof runtime_dir, "%s/lilypad", xdg_runtime ? xdg_runtime : "/tmp");

    char recording_state[PATH_MAX + 32];
    snprintf(recording_state, sizeof recording_state, "%s/recording.json", runtime_dir);
    if (recording_pick && access(recording_state, F_OK) == 0)
        exec_cli(command, NULL, -1);

    if (mkdir(runtime_dir, 0700) < 0 && errno != EEXIST)
        exec_cli(command, NULL, -1);
    char lock_path[PATH_MAX + 32];
    snprintf(lock_path, sizeof lock_path, "%s/select.lock", runtime_dir);
    int lock_fd = open(lock_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (lock_fd < 0)
        exec_cli(command, NULL, -1);
    if (flock(lock_fd, LOCK_EX | LOCK_NB) < 0)
        return errno == EWOULDBLOCK ? 0 : 1;

    size_t shell_dir_length = strlen(shell_dir);
    while (shell_dir_length > 1 && shell_dir[shell_dir_length - 1] == '/')
        shell_dir[--shell_dir_length] = '\0';
    char socket_path[PATH_MAX + 64];
    snprintf(socket_path, sizeof socket_path, "%s/shell-%08x.sock", runtime_dir, fnv1a32(shell_dir));

    char output[OUTPUT_NAME_MAX];
    if (focused_output(output) < 0) {
        close(lock_fd);
        exec_cli(command, NULL, -1);
    }
    trace("pick focused output", started);

    char token[64];
    struct timespec monotonic;
    clock_gettime(CLOCK_MONOTONIC, &monotonic);
    snprintf(token, sizeof token, "%d-%lld", (int)getpid(),
             (long long)monotonic.tv_sec * 1000000000LL + monotonic.tv_nsec);

    char request[PATH_MAX], reply[REPLY_MAX];
    snprintf(request, sizeof request, "[\"%s\", \"%s\", \"%s\"]\n",
             recording_pick ? "selectRecord" : "selectImage", token, output);
    if (unix_request(socket_path, request, reply, sizeof reply) < 0 || strncmp(reply, "ok\t", 3) != 0) {
        trace("pick select unanswered, falling back", started);
        close(lock_fd);
        exec_cli(command, NULL, -1);
    }
    trace("pick select via socket", started);
    exec_cli(command, token, lock_fd);
}
