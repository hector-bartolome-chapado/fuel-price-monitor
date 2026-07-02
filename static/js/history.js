(() => {
  let historyChart = null;

  function initDrawer() {
    const openBtn = document.getElementById("historyDrawerOpen");
    const closeBtn = document.getElementById("historyDrawerClose");
    const overlay = document.getElementById("historyDrawerOverlay");
    const drawer = document.getElementById("historyDrawer");

    if (!overlay || !drawer) {
      return;
    }

    const openDrawer = () => {
      overlay.classList.remove("hidden");
      drawer.classList.remove("translate-x-full");
      document.body.classList.add("overflow-hidden");
    };

    const closeDrawer = () => {
      overlay.classList.add("hidden");
      drawer.classList.add("translate-x-full");
      document.body.classList.remove("overflow-hidden");
    };

    if (openBtn) {
      openBtn.addEventListener("click", openDrawer);
    }
    if (closeBtn) {
      closeBtn.addEventListener("click", closeDrawer);
    }
    overlay.addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeDrawer();
      }
    });
  }

  function buildTrendChart(data) {
    const canvas = document.getElementById("historyTrendChart");
    if (!canvas || !window.Chart) {
      return;
    }

    const chartData = data && data.chart ? data.chart : { labels: [], datasets: [] };
    if (!chartData.datasets || !chartData.datasets.length) {
      return;
    }

    const flatValues = chartData.datasets
      .flatMap((dataset) => dataset.data || [])
      .filter((value) => value !== null && value !== undefined);

    const min = flatValues.length ? Math.min(...flatValues) : 0;
    const max = flatValues.length ? Math.max(...flatValues) : 0;
    const pad = Math.max(0.015, (max - min) * 0.2);
    const bestLabel = data && data.kpis && data.kpis.best_supplier ? data.kpis.best_supplier.supplier : null;

    const datasets = chartData.datasets.map((dataset) => ({
      label: dataset.label,
      data: dataset.data,
      borderColor: dataset.borderColor,
      backgroundColor: "transparent",
      borderWidth: dataset.label === bestLabel ? 4 : 2.25,
      pointRadius: (context) => {
        const values = context.dataset.data || [];
        let lastIndex = -1;
        for (let i = values.length - 1; i >= 0; i -= 1) {
          if (values[i] !== null && values[i] !== undefined) {
            lastIndex = i;
            break;
          }
        }
        return context.dataIndex === lastIndex ? 4 : 0;
      },
      pointHoverRadius: 6,
      pointBackgroundColor: dataset.borderColor,
      pointBorderColor: "#ffffff",
      pointBorderWidth: 2,
      borderCapStyle: "round",
      borderJoinStyle: "round",
      tension: 0.28,
      spanGaps: true,
      fill: false,
      averagePrice: dataset.average_price,
      latestPrice: dataset.latest_price,
    }));

    historyChart = new Chart(canvas, {
      type: "line",
      data: {
        labels: chartData.labels,
        datasets,
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: {
          mode: "index",
          intersect: false,
        },
        layout: {
          padding: { top: 6, right: 12, bottom: 0, left: 8 },
        },
        plugins: {
          legend: {
            display: false,
          },
          tooltip: {
            backgroundColor: "#0f172a",
            titleColor: "#f8fafc",
            bodyColor: "#f8fafc",
            padding: 12,
            displayColors: false,
            callbacks: {
              label: (context) => {
                const dataset = context.dataset;
                const parts = [`${dataset.label}: ${context.raw.toFixed(3)} EUR/L`];
                if (typeof dataset.averagePrice === "number") {
                  parts.push(`Media periodo: ${dataset.averagePrice.toFixed(3)} EUR/L`);
                }
                return parts;
              },
            },
          },
        },
        scales: {
          y: {
            suggestedMin: Math.max(0, min - pad),
            suggestedMax: max + pad,
            grid: {
              color: "rgba(148, 163, 184, 0.18)",
              drawBorder: false,
            },
            ticks: {
              color: "#64748b",
              callback: (value) => `${Number(value).toFixed(3)} EUR/L`,
              maxTicksLimit: 6,
              font: {
                family: "Inter",
                size: 11,
              },
            },
          },
          x: {
            grid: {
              display: false,
            },
            ticks: {
              color: "#64748b",
              font: {
                family: "Inter",
                size: 11,
                weight: "600",
              },
            },
          },
        },
      },
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    const data = window.historyPageData || null;
    initDrawer();
    buildTrendChart(data);
  });
})();
