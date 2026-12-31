using System.Net;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace Squawk.Services;

/// <summary>
/// HTTPS for the local network. Headset browsers only offer WebXR on secure pages, and no
/// public authority will issue a certificate for a private address, so blip keeps its own
/// small certificate authority (created once, private key readable only by this user) and
/// signs a fresh server certificate for this machine's current names and addresses at each
/// start. A device trusts the pages by installing the authority's public certificate.
/// </summary>
public static class LocalCertificate
{
    public sealed record Result(X509Certificate2 Server, byte[] AuthorityDer);

    public static Result Create(string directory, IEnumerable<string> dnsNames, IEnumerable<IPAddress> addresses)
    {
        using X509Certificate2 authority = LoadOrCreateAuthority(Path.Combine(directory, "local-ca.pfx"));

        using ECDsa key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        var request = new CertificateRequest("CN=blip", key, HashAlgorithmName.SHA256);
        var names = new SubjectAlternativeNameBuilder();
        foreach (string name in dnsNames.Distinct(StringComparer.OrdinalIgnoreCase)) names.AddDnsName(name);
        foreach (IPAddress address in addresses.Distinct()) names.AddIpAddress(address);
        request.CertificateExtensions.Add(names.Build());
        request.CertificateExtensions.Add(new X509BasicConstraintsExtension(false, false, 0, true));
        request.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.DigitalSignature, true));
        request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension([new Oid("1.3.6.1.5.5.7.3.1")], false));   // server authentication
        request.CertificateExtensions.Add(X509AuthorityKeyIdentifierExtension.CreateFromCertificate(authority, true, false));

        // Apple devices reject server certificates valid for much more than a year.
        DateTimeOffset now = DateTimeOffset.UtcNow;
        DateTimeOffset until = now.AddDays(390) < authority.NotAfter ? now.AddDays(390) : authority.NotAfter;
        using X509Certificate2 signed = request.Create(authority, now.AddDays(-1), until, RandomNumberGenerator.GetBytes(16));
        using X509Certificate2 withKey = signed.CopyWithPrivateKey(key);
        // Round-trip through PKCS#12 so the key is held in a form every TLS stack accepts.
        X509Certificate2 server = X509CertificateLoader.LoadPkcs12(withKey.Export(X509ContentType.Pkcs12), null);
        return new Result(server, authority.RawData);
    }

    private static X509Certificate2 LoadOrCreateAuthority(string path)
    {
        if (File.Exists(path))
        {
            try
            {
                X509Certificate2 stored = X509CertificateLoader.LoadPkcs12FromFile(path, null, X509KeyStorageFlags.Exportable);
                if (stored.NotAfter > DateTime.Now.AddDays(30)) return stored;
                stored.Dispose();
            }
            catch (CryptographicException) { /* unreadable: replace it */ }
        }

        using ECDsa key = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        var request = new CertificateRequest($"CN=blip local authority ({Environment.MachineName})", key, HashAlgorithmName.SHA256);
        request.CertificateExtensions.Add(new X509BasicConstraintsExtension(true, true, 0, true));
        request.CertificateExtensions.Add(new X509KeyUsageExtension(X509KeyUsageFlags.KeyCertSign | X509KeyUsageFlags.CrlSign, true));
        request.CertificateExtensions.Add(new X509SubjectKeyIdentifierExtension(request.PublicKey, false));
        DateTimeOffset now = DateTimeOffset.UtcNow;
        using X509Certificate2 created = request.CreateSelfSigned(now.AddDays(-1), now.AddYears(10));
        byte[] pfx = created.Export(X509ContentType.Pkcs12);

        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var options = new FileStreamOptions { Mode = FileMode.Create, Access = FileAccess.Write };
        if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
        using (var file = new FileStream(path, options)) file.Write(pfx);
        return X509CertificateLoader.LoadPkcs12(pfx, null, X509KeyStorageFlags.Exportable);
    }
}
