/*
 * Dr.MCET Smart Hostel Attendance Management System
 * C Attendance Processing & Analytics Module (c_modules/attendance.c)
 *
 * Reads structured attendance records from stdin and computes:
 *  - Present, Late, On Leave, Absent counts
 *  - Raw and leave-adjusted attendance percentages
 *  - Institutional attendance eligibility status (>=75% Regular, 65-74.9% Warning, <65% Shortage)
 *  - Current and best attendance streaks
 *  - Month-by-month breakdown statistics
 *  - Batch hosteller statistics for Warden/Admin analytics
 *
 * Build:
 *   gcc -O2 -std=c99 -Wall -Wextra -o attendance_processor.exe attendance.c
 *
 * Modes:
 *   attendance_processor --mode=summary   (input lines: YYYY-MM-DD|SESSION|STATUS)
 *   attendance_processor --mode=batch     (input lines: STUDENT_ID|REG_NO|YYYY-MM-DD|SESSION|STATUS)
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>

#define MAX_LINE_LEN 512
#define MAX_MONTH_LEN 8
#define MAX_DATE_LEN 16
#define MAX_REG_LEN 32

typedef struct {
    char date[MAX_DATE_LEN];
    char session[16];
    char status; /* 'P' = Present, 'T' = Late, 'L' = On Leave, 'A' = Absent */
} Record;

typedef struct {
    char month[MAX_MONTH_LEN]; /* YYYY-MM */
    int total;
    int present;
    int late;
    int on_leave;
    int absent;
} MonthStat;

typedef struct {
    int student_id;
    char reg_no[MAX_REG_LEN];
    Record *records;
    int count;
    int capacity;
} StudentBucket;

static void trim_newline(char *s) {
    size_t len = strlen(s);
    while (len > 0 && (s[len - 1] == '\n' || s[len - 1] == '\r' || s[len - 1] == ' ' || s[len - 1] == '\t')) {
        s[--len] = '\0';
    }
}

static char normalize_status(const char *s) {
    if (!s || !s[0]) return 'A';
    char c = (char)toupper((unsigned char)s[0]);
    if (c == 'P' || c == 'T' || c == 'L' || c == 'A') {
        return c;
    }
    return 'A';
}

static int compare_records(const void *a, const void *b) {
    const Record *ra = (const Record *)a;
    const Record *rb = (const Record *)b;
    int cmp = strcmp(ra->date, rb->date);
    if (cmp != 0) return cmp;
    /* MORNING before EVENING */
    return strcmp(ra->session, rb->session);
}

static int compare_months(const void *a, const void *b) {
    const MonthStat *ma = (const MonthStat *)a;
    const MonthStat *mb = (const MonthStat *)b;
    return strcmp(ma->month, mb->month);
}

static void print_json_escaped(const char *s) {
    putchar('"');
    for (const char *p = s; *p; ++p) {
        if (*p == '"' || *p == '\\') {
            putchar('\\');
            putchar(*p);
        } else if ((unsigned char)*p >= 0x20) {
            putchar(*p);
        }
    }
    putchar('"');
}

static const char *eligibility_label(double eff_pct, int total) {
    if (total == 0) return "No Records";
    if (eff_pct >= 75.0) return "Regular (>=75%)";
    if (eff_pct >= 65.0) return "Condonation Warning (65-74.9%)";
    return "Attendance Shortage (<65%)";
}

typedef struct {
    int total;
    int present;
    int late;
    int on_leave;
    int absent;
    int attended;
    double raw_pct;
    double effective_pct;
    int current_streak;
    int best_streak;
    MonthStat *months;
    int month_count;
} SummaryResult;

static SummaryResult compute_summary(Record *records, int count) {
    SummaryResult res;
    memset(&res, 0, sizeof(res));

    if (count <= 0) {
        return res;
    }

    qsort(records, (size_t)count, sizeof(Record), compare_records);

    int month_cap = 16;
    res.months = (MonthStat *)calloc((size_t)month_cap, sizeof(MonthStat));
    if (!res.months) {
        fprintf(stderr, "Memory allocation failed\n");
        exit(2);
    }

    int streak = 0;
    for (int i = 0; i < count; ++i) {
        char st = records[i].status;
        res.total++;

        if (st == 'P') {
            res.present++;
            streak++;
        } else if (st == 'T') {
            res.late++;
            streak++;
        } else if (st == 'L') {
            res.on_leave++;
            /* Leave does not break positive streak, nor increment attended */
        } else {
            res.absent++;
            streak = 0;
        }
        if (streak > res.best_streak) {
            res.best_streak = streak;
        }

        char ym[MAX_MONTH_LEN] = "0000-00";
        if (strlen(records[i].date) >= 7) {
            memcpy(ym, records[i].date, 7);
            ym[7] = '\0';
        }

        int found_idx = -1;
        for (int m = 0; m < res.month_count; ++m) {
            if (strcmp(res.months[m].month, ym) == 0) {
                found_idx = m;
                break;
            }
        }
        if (found_idx == -1) {
            if (res.month_count >= month_cap) {
                month_cap *= 2;
                MonthStat *tmp = (MonthStat *)realloc(res.months, (size_t)month_cap * sizeof(MonthStat));
                if (!tmp) {
                    free(res.months);
                    fprintf(stderr, "Memory reallocation failed\n");
                    exit(2);
                }
                res.months = tmp;
            }
            found_idx = res.month_count++;
            memset(&res.months[found_idx], 0, sizeof(MonthStat));
            snprintf(res.months[found_idx].month, MAX_MONTH_LEN, "%s", ym);
        }

        res.months[found_idx].total++;
        if (st == 'P') res.months[found_idx].present++;
        else if (st == 'T') res.months[found_idx].late++;
        else if (st == 'L') res.months[found_idx].on_leave++;
        else res.months[found_idx].absent++;
    }

    res.current_streak = streak;
    res.attended = res.present + res.late;
    res.raw_pct = res.total > 0 ? ((double)res.attended * 100.0) / (double)res.total : 0.0;

    int working_sessions = res.total - res.on_leave;
    if (working_sessions > 0) {
        res.effective_pct = ((double)res.attended * 100.0) / (double)working_sessions;
    } else if (res.total > 0) {
        res.effective_pct = 100.0;
    } else {
        res.effective_pct = 0.0;
    }

    if (res.month_count > 1) {
        qsort(res.months, (size_t)res.month_count, sizeof(MonthStat), compare_months);
    }

    return res;
}

static void print_summary_json(const SummaryResult *res, int include_months) {
    printf("{");
    printf("\"engine\":\"C-Native (attendance_processor)\",");
    printf("\"total_sessions\":%d,", res->total);
    printf("\"present_count\":%d,", res->present);
    printf("\"late_count\":%d,", res->late);
    printf("\"leave_count\":%d,", res->on_leave);
    printf("\"absent_count\":%d,", res->absent);
    printf("\"attended_sessions\":%d,", res->attended);
    printf("\"raw_percentage\":%.2f,", res->raw_pct);
    printf("\"effective_percentage\":%.2f,", res->effective_pct);
    printf("\"eligibility_status\":");
    print_json_escaped(eligibility_label(res->effective_pct, res->total));
    printf(",\"current_streak\":%d,", res->current_streak);
    printf("\"best_streak\":%d", res->best_streak);

    if (include_months) {
        printf(",\"monthly_stats\":[");
        for (int i = 0; i < res->month_count; ++i) {
            const MonthStat *m = &res->months[i];
            int m_att = m->present + m->late;
            int m_work = m->total - m->on_leave;
            double m_raw = m->total > 0 ? ((double)m_att * 100.0) / (double)m->total : 0.0;
            double m_eff = m_work > 0 ? ((double)m_att * 100.0) / (double)m_work : (m->total > 0 ? 100.0 : 0.0);

            if (i > 0) printf(",");
            printf("{\"month\":");
            print_json_escaped(m->month);
            printf(",\"total\":%d,\"present\":%d,\"late\":%d,\"on_leave\":%d,\"absent\":%d,\"percentage\":%.2f,\"effective_percentage\":%.2f}",
                   m->total, m->present, m->late, m->on_leave, m->absent, m_raw, m_eff);
        }
        printf("]");
    }
    printf("}");
}

static int run_summary_mode(void) {
    int cap = 128;
    int count = 0;
    Record *records = (Record *)malloc((size_t)cap * sizeof(Record));
    if (!records) return 2;

    char line[MAX_LINE_LEN];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        trim_newline(line);
        if (line[0] == '\0') continue;

        char *p1 = strchr(line, '|');
        if (!p1) continue;
        *p1 = '\0';
        char *p2 = strchr(p1 + 1, '|');
        if (!p2) continue;
        *p2 = '\0';

        if (count >= cap) {
            cap *= 2;
            Record *tmp = (Record *)realloc(records, (size_t)cap * sizeof(Record));
            if (!tmp) {
                free(records);
                return 2;
            }
            records = tmp;
        }

        snprintf(records[count].date, MAX_DATE_LEN, "%.15s", line);
        snprintf(records[count].session, sizeof(records[count].session), "%.15s", p1 + 1);
        records[count].status = normalize_status(p2 + 1);
        count++;
    }

    SummaryResult res = compute_summary(records, count);
    print_summary_json(&res, 1);
    putchar('\n');

    free(res.months);
    free(records);
    return 0;
}

static int run_batch_mode(void) {
    int bucket_cap = 64;
    int bucket_count = 0;
    StudentBucket *buckets = (StudentBucket *)calloc((size_t)bucket_cap, sizeof(StudentBucket));
    if (!buckets) return 2;

    char line[MAX_LINE_LEN];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        trim_newline(line);
        if (line[0] == '\0') continue;

        /* STUDENT_ID|REG_NO|YYYY-MM-DD|SESSION|STATUS */
        char *parts[5] = {NULL};
        int idx = 0;
        char *cur = line;
        parts[idx++] = cur;
        while (*cur && idx < 5) {
            if (*cur == '|') {
                *cur = '\0';
                parts[idx++] = cur + 1;
            }
            cur++;
        }
        if (idx < 5) continue;

        int sid = atoi(parts[0]);
        int b_idx = -1;
        for (int i = 0; i < bucket_count; ++i) {
            if (buckets[i].student_id == sid) {
                b_idx = i;
                break;
            }
        }
        if (b_idx == -1) {
            if (bucket_count >= bucket_cap) {
                bucket_cap *= 2;
                StudentBucket *tmp = (StudentBucket *)realloc(buckets, (size_t)bucket_cap * sizeof(StudentBucket));
                if (!tmp) return 2;
                buckets = tmp;
            }
            b_idx = bucket_count++;
            buckets[b_idx].student_id = sid;
            snprintf(buckets[b_idx].reg_no, MAX_REG_LEN, "%.31s", parts[1]);
            buckets[b_idx].capacity = 32;
            buckets[b_idx].count = 0;
            buckets[b_idx].records = (Record *)malloc((size_t)buckets[b_idx].capacity * sizeof(Record));
            if (!buckets[b_idx].records) return 2;
        }

        StudentBucket *b = &buckets[b_idx];
        if (b->count >= b->capacity) {
            b->capacity *= 2;
            Record *tmp = (Record *)realloc(b->records, (size_t)b->capacity * sizeof(Record));
            if (!tmp) return 2;
            b->records = tmp;
        }
        snprintf(b->records[b->count].date, MAX_DATE_LEN, "%.15s", parts[2]);
        snprintf(b->records[b->count].session, sizeof(b->records[b->count].session), "%.15s", parts[3]);
        b->records[b->count].status = normalize_status(parts[4]);
        b->count++;
    }

    int regular_count = 0, warning_count = 0, shortage_count = 0;
    double sum_eff = 0.0;

    printf("{\"engine\":\"C-Native (attendance_processor)\",\"students\":[");
    for (int i = 0; i < bucket_count; ++i) {
        SummaryResult res = compute_summary(buckets[i].records, buckets[i].count);
        if (res.total > 0) {
            sum_eff += res.effective_pct;
            if (res.effective_pct >= 75.0) regular_count++;
            else if (res.effective_pct >= 65.0) warning_count++;
            else shortage_count++;
        }

        if (i > 0) printf(",");
        printf("{\"student_id\":%d,\"register_number\":", buckets[i].student_id);
        print_json_escaped(buckets[i].reg_no);
        printf(",\"summary\":");
        print_summary_json(&res, 0);
        printf("}");

        free(res.months);
        free(buckets[i].records);
    }
    double avg_eff = bucket_count > 0 ? sum_eff / (double)bucket_count : 0.0;
    printf("],\"hostel_totals\":{\"student_count\":%d,\"average_effective_percentage\":%.2f,\"regular_count\":%d,\"warning_count\":%d,\"shortage_count\":%d}}\n",
           bucket_count, avg_eff, regular_count, warning_count, shortage_count);

    free(buckets);
    return 0;
}

int main(int argc, char *argv[]) {
    int batch_mode = 0;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--mode=batch") == 0) {
            batch_mode = 1;
        } else if (strcmp(argv[i], "--mode=summary") == 0) {
            batch_mode = 0;
        } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            printf("Dr.MCET C Attendance Processor v1.0\n");
            printf("Usage: attendance_processor [--mode=summary|--mode=batch]\n");
            return 0;
        }
    }

    return batch_mode ? run_batch_mode() : run_summary_mode();
}
