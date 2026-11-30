// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026 Dirk Eibach
//
//! The 6502 console: the crossover UART of the SoC (`uart_xover_*` CSRs in BAR0). Reading `uart_xover_rxtx` pops a byte the 6502 sent (when `rxempty` is 0),
//! writing it sends a byte to the 6502 (when `txfull` is 0). One reader thread always drains the UART: a console nobody watches must not fill the FIFO and stall
//! the 6502, and a terminal that connects later gets the last HISTORY bytes first. Output goes to every connected terminal through a broadcast channel.

use crate::regs::Regs;
use anyhow::{bail, Result};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Bytes of console output kept for terminals that connect later.
pub const HISTORY: usize = 64 * 1024;
const CHUNK: usize = 256; // bytes read per lock of the registers: the writer gets its turn between chunks
const IDLE_SLEEP: Duration = Duration::from_millis(4);
const TX_TIMEOUT: Duration = Duration::from_millis(500);

/// The 6502 console: a reader thread drains the crossover UART into a history ring and a broadcast channel; terminals send input through `send`.
pub struct ConsoleHub {
    regs: Mutex<Regs>,
    tx: tokio::sync::broadcast::Sender<Arc<Vec<u8>>>,
    history: Mutex<VecDeque<u8>>,
    /// Bytes the 6502 has printed since the hub started.
    pub rx_bytes: AtomicU64,
    /// Bytes sent to the 6502.
    pub tx_bytes: AtomicU64,
}

/// The bitstream has a crossover UART (`uart_xover_*` CSRs).
pub fn available(regs: &Regs) -> bool {
    regs.has("uart_xover_rxtx") && regs.has("uart_xover_txfull") && regs.has("uart_xover_rxempty")
}

impl ConsoleHub {
    /// Starts the reader thread on `regs`; fails if the bitstream has no crossover UART.
    pub fn start(regs: Regs) -> Result<Arc<ConsoleHub>> {
        if !available(&regs) {
            bail!("this bitstream has no crossover UART (uart_xover_*)");
        }
        let (tx, _) = tokio::sync::broadcast::channel(256);
        let hub =
            Arc::new(ConsoleHub { regs: Mutex::new(regs), tx, history: Mutex::new(VecDeque::new()), rx_bytes: AtomicU64::new(0), tx_bytes: AtomicU64::new(0) });
        let h = hub.clone();
        std::thread::spawn(move || h.reader());
        Ok(hub)
    }

    fn reader(&self) {
        let mut last_error = String::new();
        loop {
            match self.drain_once() {
                Ok(0) => std::thread::sleep(IDLE_SLEEP),
                Ok(n) if n < CHUNK => std::thread::sleep(Duration::from_millis(1)),
                Ok(_) => {}
                Err(e) => {
                    let m = format!("{e:#}");
                    if m != last_error {
                        eprintln!("console: {m}");
                        last_error = m;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
            }
        }
    }

    /// Moves what the 6502 sent into the history and to the terminals; returns the number of bytes.
    fn drain_once(&self) -> Result<usize> {
        let mut chunk = Vec::new();
        {
            let mut r = self.regs.lock().unwrap();
            while chunk.len() < CHUNK && r.read("uart_xover_rxempty")? & 1 == 0 {
                chunk.push((r.read("uart_xover_rxtx")? & 0xff) as u8);
            }
        }
        if chunk.is_empty() {
            return Ok(0);
        }
        self.rx_bytes.fetch_add(chunk.len() as u64, Ordering::Relaxed);
        let n = chunk.len();
        let mut h = self.history.lock().unwrap(); // held while sending: a subscriber sees every byte exactly once (history, then the stream)
        h.extend(chunk.iter());
        while h.len() > HISTORY {
            h.pop_front();
        }
        let _ = self.tx.send(Arc::new(chunk));
        Ok(n)
    }

    /// The history so far and a receiver for everything after it.
    pub fn subscribe(&self) -> (Vec<u8>, tokio::sync::broadcast::Receiver<Arc<Vec<u8>>>) {
        let h = self.history.lock().unwrap();
        (h.iter().copied().collect(), self.tx.subscribe())
    }

    /// Sends bytes to the 6502, waiting for room in the UART FIFO (a byte at a time, the reader gets its turns in between).
    pub fn send(&self, data: &[u8]) -> Result<usize> {
        for (i, b) in data.iter().enumerate() {
            let end = Instant::now() + TX_TIMEOUT;
            loop {
                {
                    let mut r = self.regs.lock().unwrap();
                    if r.read("uart_xover_txfull")? & 1 == 0 {
                        r.write("uart_xover_rxtx", *b as u32)?;
                        break;
                    }
                }
                if Instant::now() > end {
                    self.tx_bytes.fetch_add(i as u64, Ordering::Relaxed);
                    bail!("the 6502 does not take input (UART FIFO full for {} ms): {i} of {} bytes sent", TX_TIMEOUT.as_millis(), data.len());
                }
                std::thread::sleep(Duration::from_millis(1));
            }
        }
        self.tx_bytes.fetch_add(data.len() as u64, Ordering::Relaxed);
        Ok(data.len())
    }
}
