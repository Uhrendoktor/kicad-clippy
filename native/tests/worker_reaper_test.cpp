#include "worker_reaper.hpp"

#include <atomic>
#include <cassert>
#include <chrono>
#include <thread>
#include <utility>

int main()
{
    using kicad_clippy::native_detail::RetiredWorkerThreads;
    using kicad_clippy::native_detail::RustLintJob;

    {
        RetiredWorkerThreads registry;
        auto job = std::make_shared<RustLintJob>();
        std::atomic<bool> release_worker{false};
        std::atomic<bool> worker_started{false};

        std::thread worker([&registry, &release_worker, &worker_started, job]() {
            worker_started.store(true, std::memory_order_release);
            while (!release_worker.load(std::memory_order_acquire))
                std::this_thread::yield();
            job->complete.store(true, std::memory_order_release);
            registry.notify_completion();
        });
        registry.retain(std::move(worker), job);

        const auto start_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
        while (!worker_started.load(std::memory_order_acquire) &&
               std::chrono::steady_clock::now() < start_deadline)
            std::this_thread::yield();

        assert(worker_started.load(std::memory_order_acquire));
        assert(registry.pending_count() == 1);
        assert(!registry.wait_until_idle_for(std::chrono::milliseconds(25)));

        release_worker.store(true, std::memory_order_release);
        assert(registry.wait_until_idle_for(std::chrono::seconds(5)));
        assert(registry.pending_count() == 0);
    }

    // Module teardown must also join an in-flight call even if it has not
    // published its completion flag yet.
    std::atomic<bool> teardown_worker_finished{false};
    {
        RetiredWorkerThreads registry;
        auto job = std::make_shared<RustLintJob>();
        std::thread worker([&teardown_worker_finished]() {
            std::this_thread::sleep_for(std::chrono::milliseconds(25));
            teardown_worker_finished.store(true, std::memory_order_release);
        });
        registry.retain(std::move(worker), job);
    }
    assert(teardown_worker_finished.load(std::memory_order_acquire));
    return 0;
}
