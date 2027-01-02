/**
 * @file worker_reaper.hpp
 * @brief Module-owned retirement and joining for native Rust worker threads.
 */
#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace kicad_clippy::native_detail
{
struct RustLintJob
{
    std::atomic<bool> complete{false};
    std::mutex mutex;
    std::string response;
};

class RetiredWorkerThreads final
{
    struct Worker
    {
        std::thread thread;
        std::shared_ptr<RustLintJob> job;
    };

    mutable std::mutex mutex;
    std::condition_variable changed;
    std::condition_variable idle;
    std::vector<Worker> workers;
    std::size_t joining_workers{};
    bool stopping{};
    std::thread reaper;

    bool has_completed_worker() const
    {
        return std::any_of(workers.begin(), workers.end(), [](const Worker& worker) {
            return worker.job->complete.load(std::memory_order_acquire);
        });
    }

    void reap()
    {
        for (;;) {
            std::thread completed;
            {
                std::unique_lock<std::mutex> lock(mutex);
                changed.wait(lock, [this]() { return stopping || has_completed_worker(); });
                const auto found = std::find_if(
                    workers.begin(), workers.end(), [this](const Worker& worker) {
                        return stopping || worker.job->complete.load(std::memory_order_acquire);
                    });
                if (found == workers.end())
                    return;

                completed = std::move(found->thread);
                workers.erase(found);
                ++joining_workers;
            }

            if (completed.joinable())
                completed.join();

            {
                std::lock_guard<std::mutex> lock(mutex);
                --joining_workers;
            }
            idle.notify_all();
        }
    }

  public:
    RetiredWorkerThreads() : reaper([this]() { reap(); }) {}

    RetiredWorkerThreads(const RetiredWorkerThreads&) = delete;
    RetiredWorkerThreads& operator=(const RetiredWorkerThreads&) = delete;

    ~RetiredWorkerThreads()
    {
        {
            std::lock_guard<std::mutex> lock(mutex);
            stopping = true;
        }
        changed.notify_all();
        if (reaper.joinable())
            reaper.join();
    }

    void retain(std::thread&& worker, std::shared_ptr<RustLintJob> job)
    {
        if (!worker.joinable() || !job)
            throw std::invalid_argument("retired worker needs a joinable thread and completion state");

        {
            std::lock_guard<std::mutex> lock(mutex);
            if (stopping)
                throw std::logic_error("worker reaper is shutting down");
            // Allocate an empty slot before moving the caller's joinable thread.
            // If allocation fails, the caller still owns it and can join safely.
            workers.emplace_back();
            auto& retired = workers.back();
            retired.job = std::move(job);
            retired.thread = std::move(worker);
        }
        changed.notify_one();
    }

    void notify_completion() noexcept { changed.notify_one(); }

    std::size_t pending_count() const
    {
        std::lock_guard<std::mutex> lock(mutex);
        return workers.size() + joining_workers;
    }

    bool wait_until_idle_for(std::chrono::milliseconds timeout)
    {
        std::unique_lock<std::mutex> lock(mutex);
        return idle.wait_for(lock, timeout, [this]() {
            return workers.empty() && joining_workers == 0;
        });
    }
};

inline RetiredWorkerThreads& retired_worker_threads()
{
    static RetiredWorkerThreads registry;
    return registry;
}
} // namespace kicad_clippy::native_detail
