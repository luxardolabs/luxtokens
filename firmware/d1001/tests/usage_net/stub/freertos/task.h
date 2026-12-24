#pragma once
#include "FreeRTOS.h"
struct Tcb { std::mutex m; std::condition_variable cv; unsigned n = 0; };
typedef Tcb *TaskHandle_t;
inline TaskHandle_t &self_task() { static TaskHandle_t t; return t; }
inline int xTaskCreatePinnedToCore(void (*f)(void *), const char *, uint32_t, void *a, int, TaskHandle_t *h, int) {
  *h = new Tcb; self_task() = *h; std::thread(f, a).detach(); return 1; }
inline void xTaskNotifyGive(TaskHandle_t t) { std::lock_guard<std::mutex> l(t->m); t->n++; t->cv.notify_one(); }
inline unsigned ulTaskNotifyTake(int, unsigned) { TaskHandle_t t = self_task(); std::unique_lock<std::mutex> l(t->m);
  t->cv.wait(l, [&] { return t->n > 0; }); unsigned v = t->n; t->n = 0; return v; }
inline unsigned uxTaskGetStackHighWaterMark(void *) { return 0; }
