//! Platform trust roots, loaded once per helper process.

use rustls::RootCertStore;
use rustls::pki_types::CertificateDer;

/// Reading the platform certificate store is the slow part of building a TLS
/// client: about 100 ms from the macOS keychain. The helper reads it once at
/// startup, so neither a new account's HTTP client nor a new WebSocket
/// connection pays that cost inside its response deadline.
pub(crate) struct NativeRoots {
    certificates: Vec<CertificateDer<'static>>,
    store: RootCertStore,
}

impl NativeRoots {
    /// Keeps the parsable certificates; platform stores often contain ancient
    /// or malformed roots, which TLS clients skip.
    pub(crate) fn load() -> Self {
        let mut store = RootCertStore::empty();
        let certificates = rustls_native_certs::load_native_certs()
            .certs
            .into_iter()
            .filter(|certificate| store.add(certificate.clone()).is_ok())
            .collect();
        Self {
            certificates,
            store,
        }
    }

    pub(crate) fn certificates(&self) -> &[CertificateDer<'static>] {
        &self.certificates
    }

    pub(crate) fn store(&self) -> &RootCertStore {
        &self.store
    }
}
