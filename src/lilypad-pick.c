#define _GNU_SOURCE
#include <dirent.h>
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

static void md5_hex(const char *message, char hex[33])
{
    static const uint32_t k[64] = {
        0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613, 0xfd469501,
        0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193, 0xa679438e, 0x49b40821,
        0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d, 0x02441453, 0xd8a1e681, 0xe7d3fbc8,
        0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed, 0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a,
        0xfffa3942, 0x8771f681, 0x6d9d6122, 0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70,
        0x289b7ec6, 0xeaa127fa, 0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665,
        0xf4292244, 0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
        0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb, 0xeb86d391,
    };
    static const uint8_t shift[64] = {
        7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
        5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
        4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
        6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21,
    };
    uint32_t h[4] = {0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476};
    size_t length = strlen(message);
    size_t padded = (length + 8) / 64 * 64 + 64;
    uint8_t *data = calloc(padded, 1);
    if (!data)
        exit(1);
    memcpy(data, message, length);
    data[length] = 0x80;
    uint64_t bits = (uint64_t)length * 8;
    for (int i = 0; i < 8; i++)
        data[padded - 8 + i] = (uint8_t)(bits >> (8 * i));
    for (size_t block = 0; block < padded; block += 64) {
        uint32_t w[16];
        for (int i = 0; i < 16; i++)
            w[i] = (uint32_t)data[block + i * 4] | (uint32_t)data[block + i * 4 + 1] << 8 |
                   (uint32_t)data[block + i * 4 + 2] << 16 | (uint32_t)data[block + i * 4 + 3] << 24;
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3];
        for (int i = 0; i < 64; i++) {
            uint32_t f;
            int g;
            if (i < 16) {
                f = (b & c) | (~b & d);
                g = i;
            } else if (i < 32) {
                f = (d & b) | (~d & c);
                g = (5 * i + 1) % 16;
            } else if (i < 48) {
                f = b ^ c ^ d;
                g = (3 * i + 5) % 16;
            } else {
                f = c ^ (b | ~d);
                g = (7 * i) % 16;
            }
            uint32_t rotated = a + f + k[i] + w[g];
            a = d;
            d = c;
            c = b;
            b += rotated << shift[i] | rotated >> (32 - shift[i]);
        }
        h[0] += a;
        h[1] += b;
        h[2] += c;
        h[3] += d;
    }
    free(data);
    for (int i = 0; i < 16; i++)
        sprintf(hex + i * 2, "%02x", (h[i / 4] >> (8 * (i % 4))) & 0xff);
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

static void remove_picker_files(void)
{
    static const struct {
        const char *prefix, *suffix;
    } stale[] = {{"freeze-", ".ppm"}, {"regions-", ".json"}, {"annotated-", ".ppm"}};
    DIR *dir = opendir(runtime_dir);
    if (!dir)
        return;
    struct dirent *entry;
    while ((entry = readdir(dir))) {
        size_t length = strlen(entry->d_name);
        for (size_t i = 0; i < sizeof stale / sizeof stale[0]; i++) {
            size_t prefix = strlen(stale[i].prefix), suffix = strlen(stale[i].suffix);
            if (length >= prefix + suffix && !strncmp(entry->d_name, stale[i].prefix, prefix) &&
                !strcmp(entry->d_name + length - suffix, stale[i].suffix))
                unlinkat(dirfd(dir), entry->d_name, 0);
        }
    }
    closedir(dir);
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

    char hash[33], socket_path[PATH_MAX + 64];
    md5_hex(shell_dir, hash);
    snprintf(socket_path, sizeof socket_path, "%s/shell-%.8s.sock", runtime_dir, hash);

    char output[OUTPUT_NAME_MAX];
    if (focused_output(output) < 0) {
        close(lock_fd);
        exec_cli(command, NULL, -1);
    }
    trace("pick focused output", started);

    remove_picker_files();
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
